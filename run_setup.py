
import pyodbc
import os
from dotenv import load_dotenv

load_dotenv()

DB_SERVER = os.getenv('DB_HOST')
DB_PORT = os.getenv('DB_PORT', '1433')
DB_NAME = os.getenv('DB_NAME', 'HRMS')
DB_USER = os.getenv('DB_USER')
DB_PASSWORD = os.getenv('DB_PASSWORD')

def get_connection():
    available = pyodbc.drivers()
    driver_name = next((d for d in available if 'ODBC Driver 17' in d or 'ODBC Driver 18' in d), None)
    if not driver_name:
        raise RuntimeError("No SQL ODBC driver found.")
    
    conn_str = (
        f'Driver={{{driver_name}}};'
        f'Server=tcp:{DB_SERVER},{DB_PORT};'
        f'Database={DB_NAME};'
        f'Uid={DB_USER};'
        f'Pwd={DB_PASSWORD};'
        f'Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30;'
    )
    return pyodbc.connect(conn_str)

def run_sql_file(filepath):
    with open(filepath, 'r') as f:
        sql = f.read()
    
    conn = get_connection()
    cursor = conn.cursor()
    
    # Split by blocks or just execute as one (if standard SQL Server script)
    # Note: T-SQL doesn't always like multiple blocks without GO, but here I used single script logic.
    try:
        # Standard execute doesn't support GO, so I'll split by logic if needed, 
        # but my script doesn't use GO.
        cursor.execute(sql)
        conn.commit()
        print("Schema setup successful.")
    except Exception as e:
        print(f"Error: {e}")
        conn.rollback()
    finally:
        cursor.close()
        conn.close()

if __name__ == "__main__":
    run_sql_file('setup_enterprise_schema.sql')
