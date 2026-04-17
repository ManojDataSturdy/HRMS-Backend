"""
Script to ingest Employee Handbook into PostgreSQL (pgvector).

***IMPORTANT***
This repository has migrated its primary database to Azure SQL
Database. The vector search functionality (pgvector, jsonb) was
implemented on a separate PostgreSQL instance. This script will not
work against SQL Server because it uses Postgres-specific types and
syntax (`::vector`, `::jsonb`, `NOW()`, etc.).

If you still need vector search, either maintain a PostgreSQL server or
adapt the code to use an external vector store (e.g. Azure Cognitive
Search, Pinecone) and modify this script accordingly.

Run this script only if you have a compatible PostgreSQL target.
"""

import os
import json
import requests
from dotenv import load_dotenv
from docx import Document
from openai import AzureOpenAI
from langchain_text_splitters import RecursiveCharacterTextSplitter
import time
import random
# NOTE: do NOT import get_connection from db_connection here.
# db_connection.get_connection returns a SQL Server (pyodbc) connection.
# store_in_postgres() uses psycopg2/pgvector — import psycopg2 directly inside that function.

load_dotenv()

# Azure OpenAI Configuration
AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT")
AZURE_OPENAI_API_KEY = os.getenv("AZURE_OPENAI_API_KEY")
AZURE_OPENAI_API_VERSION = os.getenv("AZURE_OPENAI_API_VERSION", "2023-05-15")
AZURE_EMBEDDING_DEPLOYMENT = os.getenv("AZURE_EMBEDDING_DEPLOYMENT", "text-embedding-3-small").strip()

# Employee Handbook URL (signed URL - still accessible)
HANDBOOK_URL = "https://ahoefjsjgjwpfedtukcf.supabase.co/storage/v1/object/sign/Employee%20handbook/Employee%20Handbook-DataSturdy%20Consulting%201.docx?token=eyJraWQiOiJzdG9yYWdlLXVybC1zaWduaW5nLWtleV80MmYzOWYzNy1kYmJjLTQ1NzQtOGE3Yi1hMTc5MDAwZDU2OWUiLCJhbGciOiJIUzI1NiJ9.eyJ1cmwiOiJFbXBsb3llZSBoYW5kYm9vay9FbXBsb3llZSBIYW5kYm9vay1EYXRhU3R1cmR5IENvbnN1bHRpbmcgMS5kb2N4IiwiaWF0IjoxNzcwMzYzNTMzLCJleHAiOjE4MDE4OTk1MzN9.qy-VsHUudmNQXq5W1jisqvWWVKeFMtP9-x1doDTpXT4"


def download_handbook():
    """Download the handbook from the signed URL"""
    print("Downloading Employee Handbook...")
    response = requests.get(HANDBOOK_URL)
    if response.status_code == 200:
        with open("Employee_Handbook.docx", "wb") as f:
            f.write(response.content)
        print("Downloaded successfully!")
        return "Employee_Handbook.docx"
    else:
        raise Exception(f"Failed to download handbook: {response.status_code}")


def extract_text_from_docx(filepath):
    """Extract text content from a DOCX file"""
    print("Extracting text from document...")
    doc = Document(filepath)
    full_text = []
    for para in doc.paragraphs:
        if para.text.strip():
            full_text.append(para.text)

    # Also extract from tables
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text.strip():
                    full_text.append(cell.text)

    return "\n".join(full_text)


def chunk_text(text, chunk_size=1000, chunk_overlap=200):
    """Split text into chunks for embedding"""
    print(f"Splitting text into chunks (size={chunk_size}, overlap={chunk_overlap})...")
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""]
    )
    chunks = splitter.split_text(text)
    print(f"Created {len(chunks)} chunks")
    return chunks


def generate_embeddings(chunks):
    """Generate embeddings for each chunk using Azure OpenAI"""
    print(f"Generating embeddings using Azure OpenAI (Model: {AZURE_EMBEDDING_DEPLOYMENT})...")

    client = AzureOpenAI(
        api_key=AZURE_OPENAI_API_KEY,
        api_version=AZURE_OPENAI_API_VERSION,
        azure_endpoint=AZURE_OPENAI_ENDPOINT
    )

    embeddings = []

    def safe_embed_query(text, retries=5):
        for attempt in range(retries):
            try:
                response = client.embeddings.create(input=[text], model=AZURE_EMBEDDING_DEPLOYMENT)
                return response.data[0].embedding
            except Exception as e:
                wait_time = (2 ** attempt) + random.uniform(0, 1)
                print(f"    Error on attempt {attempt+1}/{retries}: {e}")
                if attempt == retries - 1:
                    raise
                print(f"    Retrying in {wait_time:.2f} seconds...")
                time.sleep(wait_time)

    for i, chunk in enumerate(chunks):
        if i % 10 == 0:
            print(f"  Processing chunk {i+1}/{len(chunks)}...")
        time.sleep(0.5)
        embedding = safe_embed_query(chunk)
        embeddings.append(embedding)

    print(f"Generated {len(embeddings)} embeddings (dimension: {len(embeddings[0])})")
    return embeddings


def store_in_postgres(chunks, embeddings):
    """Store chunks and embeddings in PostgreSQL (Linux VM) using psycopg2.

    This function connects directly to PostgreSQL using PG_HOST, PG_DB,
    PG_USER, PG_PASSWORD environment variables (not the SQL Server db_connection).
    Requires psycopg2 and a PostgreSQL host with pgvector extension installed.
    """
    import psycopg2
    print("Storing in PostgreSQL (Linux VM)...")

    conn = psycopg2.connect(
        host=os.getenv("PG_HOST"),
        dbname=os.getenv("PG_DB"),
        user=os.getenv("PG_USER"),
        password=os.getenv("PG_PASSWORD"),
        port=int(os.getenv("PG_PORT", "5432"))
    )
    cursor = conn.cursor()

    try:
        # Clear existing data first to avoid duplicates on re-run
        cursor.execute("DELETE FROM policy_documents")
        conn.commit()
        print("  Cleared existing policy_documents data.")

        for i, (chunk, embedding) in enumerate(zip(chunks, embeddings)):
            if i % 10 == 0:
                print(f"  Inserting chunk {i+1}/{len(chunks)}...")

            metadata = json.dumps({'source': 'Employee Handbook', 'chunk_index': i})

            # pgvector expects the embedding as a list formatted as a string: '[0.1, 0.2, ...]'
            embedding_str = "[" + ",".join(str(v) for v in embedding) + "]"

            cursor.execute(
                """
                INSERT INTO policy_documents (content, embedding, metadata, created_at)
                VALUES (%s, %s::vector, %s::jsonb, NOW())
                """,
                (chunk, embedding_str, metadata)
            )

        conn.commit()
        print(f"Successfully stored {len(chunks)} chunks in PostgreSQL!")

    except Exception as e:
        conn.rollback()
        print(f"Error storing data: {e}")
        raise
    finally:
        cursor.close()
        conn.close()


def main():
    print("=" * 60)
    print("Employee Handbook Ingestion Script (Azure OpenAI)")
    print("=" * 60)

    # Validate configuration
    if not AZURE_OPENAI_API_KEY:
        raise ValueError("AZURE_OPENAI_API_KEY is not set in .env file")

    pg_host = os.getenv("DB_HOST")
    pg_db = os.getenv("DB_NAME")
    if not pg_host or not pg_db:
        raise ValueError("DB_HOST and DB_NAME must be set in .env file")

    print(f"Embedding Model: {AZURE_EMBEDDING_DEPLOYMENT}")
    print(f"Target Database: {pg_db} on {pg_host}")
    print()

    # Step 1: Download handbook
    filepath = download_handbook()

    # Step 2: Extract text
    text = extract_text_from_docx(filepath)
    print(f"Extracted {len(text)} characters of text")

    # Step 3: Chunk text
    chunks = chunk_text(text)

    # Step 4: Generate embeddings
    embeddings = generate_embeddings(chunks)

    # Step 5: Store in PostgreSQL
    store_in_postgres(chunks, embeddings)

    print("=" * 60)
    print("Ingestion complete! Policy search is now ready.")
    print("=" * 60)


if __name__ == "__main__":
    main()
