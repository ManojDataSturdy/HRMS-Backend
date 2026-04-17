"""
Database Connection Module - Azure SQL Database
Migrated from Supabase PostgreSQL to Azure SQL Database
"""

import pyodbc
from datetime import datetime, timedelta
import logging
import uuid
import os
from dotenv import load_dotenv
import requests  # For Microsoft Graph API calls
from adaptive_cards import get_leave_request_card

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# CC recipient - loaded from environment
# Note: env file uses CC_MAIL key
CC_EMAIL = os.getenv('CC_EMAIL') or os.getenv('CC_MAIL', 'neha.annam@datasturdy.com')

# Azure AD Configuration for Microsoft Graph API (Client Credentials Flow)
AZURE_TENANT_ID = os.getenv('AZURE_TENANT_ID')
AZURE_CLIENT_ID = os.getenv('AZURE_CLIENT_ID')
AZURE_CLIENT_SECRET = os.getenv('AZURE_CLIENT_SECRET')
# System sender email - used for approval/rejection notifications via Graph API
SYSTEM_SENDER_EMAIL = os.getenv('SYSTEM_SENDER_EMAIL', CC_EMAIL)


def get_graph_token_client_credentials():
    """
    Get an access token using Azure AD Client Credentials flow.
    Used for sending system emails (approval/rejection notifications)
    where no user access_token is available.
    
    Requires: Mail.Send application permission in Azure AD app registration.
    """
    token_url = f"https://login.microsoftonline.com/{AZURE_TENANT_ID}/oauth2/v2.0/token"
    
    data = {
        'client_id': AZURE_CLIENT_ID,
        'client_secret': AZURE_CLIENT_SECRET,
        'scope': 'https://graph.microsoft.com/.default',
        'grant_type': 'client_credentials'
    }
    
    response = requests.post(token_url, data=data)
    
    if response.status_code == 200:
        return response.json().get('access_token')
    else:
        logger.error(f"Failed to get client credentials token: {response.status_code} - {response.text}")
        return None


def send_email_via_graph(access_token, sender_email, to_email, cc_email, subject, html_body, use_client_credentials=False):
    """
    Sends an email via Microsoft Graph API.
    
    Args:
        access_token (str): OAuth2 access token (user delegated or client credentials)
        sender_email (str): Sender email address (used only for client credentials flow)
        to_email (str): Recipient email address
        cc_email (str): CC email address
        subject (str): Email subject
        html_body (str): HTML email body
        use_client_credentials (bool): If True, uses /users/{sender}/sendMail endpoint
    """
    if use_client_credentials:
        graph_url = f"https://graph.microsoft.com/v1.0/users/{sender_email}/sendMail"
    else:
        graph_url = "https://graph.microsoft.com/v1.0/me/sendMail"
    
    headers = {
        'Authorization': f'Bearer {access_token}',
        'Content-Type': 'application/json'
    }
    
    message_payload = {
        "message": {
            "subject": subject,
            "body": {
                "contentType": "HTML",
                "content": html_body
            },
            "toRecipients": [
                {"emailAddress": {"address": to_email}}
            ],
            "ccRecipients": [
                {"emailAddress": {"address": cc_email}}
            ] if cc_email else []
        },
        "saveToSentItems": "true"
    }
    
    response = requests.post(graph_url, headers=headers, json=message_payload)
    
    if response.status_code == 202:
        logger.info(f"Email sent via Graph API to {to_email}")
        print(f"[EMAIL-GRAPH] Email sent successfully to {to_email}")
        return True
    else:
        error_msg = f"Graph API error {response.status_code}: {response.text}"
        logger.error(error_msg)
        print(f"[EMAIL-GRAPH] {error_msg}")
        return False

# ==============================================================================
# Azure SQL Configuration
# ==============================================================================
DB_SERVER = os.getenv('DB_HOST')
DB_PORT = os.getenv('DB_PORT', '1433')
DB_NAME = os.getenv('DB_NAME', 'HRMS')
DB_USER = os.getenv('DB_USER')
DB_PASSWORD = os.getenv('DB_PASSWORD')

def get_connection():
    """
    Establishes and returns a connection to the Azure SQL Database.

    Automatically selects a suitable ODBC driver (17 or 18) from those
    installed on the host. If no driver is found, a RuntimeError with a
    helpful message is raised so the application doesn't crash with the
    generic IM002 error later on.
    """
    # determine which drivers are available
    available = pyodbc.drivers()
    driver_name = None
    for d in available:
        if 'ODBC Driver 17 for SQL Server' in d:
            driver_name = 'ODBC Driver 17 for SQL Server'
            break
        if 'ODBC Driver 18 for SQL Server' in d:
            driver_name = 'ODBC Driver 18 for SQL Server'
            break

    if not driver_name:
        msg = (
            "No suitable SQL Server ODBC driver found. "
            f"Detected drivers: {available}. "
            "Please install 'ODBC Driver 17 for SQL Server' or 'ODBC Driver 18 for SQL Server'."
        )
        logger.error(msg)
        raise RuntimeError(msg)

    try:
        connection_string = (
            f'Driver={{{driver_name}}};'
            f'Server=tcp:{DB_SERVER},{DB_PORT};'
            f'Database={DB_NAME};'
            f'Uid={DB_USER};'
            f'Pwd={DB_PASSWORD};'
            f'Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30;'
        )
        conn = pyodbc.connect(connection_string)
        return conn
    except pyodbc.Error as e:
        logger.error(f"Database connection error: {e}")
        raise


def save_chat_history(question, response, emp_no=None, session_id=None):
    """
    Saves the user question and agent response to the chat_history table.
    
    Args:
        question (str): The user's question
        response (str): The agent's response
        emp_no (str): Employee number to track which employee this chat belongs to
        session_id (int): Session ID to group this chat (optional)
    
    Returns:
        int: The chat_id of the saved chat, or None if failed
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Insert chat history with emp_no and session_id
        insert_query = """
        INSERT INTO chat_history (questions, response, created_at, emp_no, session_id)
        VALUES (?, ?, GETDATE(), ?, ?)
        """
        
        cursor.execute(insert_query, (question, response, emp_no, session_id))
        # For SQL Server, get the last insert ID using a separate query
        cursor.execute("SELECT @@IDENTITY")
        chat_id = cursor.fetchone()[0]
        conn.commit()
        
        # Update session's updated_at timestamp if session_id is provided
        if session_id:
            update_query = "UPDATE chat_sessions SET updated_at = GETDATE() WHERE session_id = ?"
            cursor.execute(update_query, (session_id,))
            conn.commit()
        
        logger.info(f"Chat history saved successfully for emp_no: {emp_no}, session_id: {session_id}, chat_id: {chat_id}")
        return int(chat_id) if chat_id else None
        
    except pyodbc.Error as e:
        logger.error(f"Error saving chat history: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def get_chat_history(limit=10, emp_no=None):
    """
    Retrieves the recent chat history from the database.
    
    Args:
        limit (int): Number of recent chats to retrieve
        emp_no (str): Employee number to filter chat history (optional)
    
    Returns:
        list: List of dictionaries containing chat history
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Retrieve recent chat history, optionally filtered by emp_no
        # convert LIMIT syntax to OFFSET/FETCH for SQL Server
        if emp_no:
            select_query = """
            SELECT chat_id, questions, response, created_at, emp_no
            FROM chat_history
            WHERE emp_no = ?
            ORDER BY created_at DESC
            OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY
            """
            cursor.execute(select_query, (emp_no, limit))
        else:
            select_query = """
            SELECT chat_id, questions, response, created_at, emp_no
            FROM chat_history
            ORDER BY created_at DESC
            OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY
            """
            cursor.execute(select_query, (limit,))
        
        rows = cursor.fetchall()
        
        chat_history = []
        for row in rows:
            chat_history.append({
                'chat_id': row[0],
                'question': row[1],
                'response': row[2],
                'created_at': row[3],
                'emp_no': row[4]
            })
        
        return chat_history
        
    except pyodbc.Error as e:
        logger.error(f"Error retrieving chat history: {e}")
        return []
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def get_last_n_chats_for_context(limit=5, exclude_chat_id=None, emp_no=None):
    """
    Retrieves the last N chat histories from the database for context.
    Returns them in chronological order (oldest to newest).
    Optionally excludes a specific chat_id to avoid including the current chat.
    
    Args:
        limit (int): Number of recent chats to retrieve (default: 5)
        exclude_chat_id (int): Chat ID to exclude from context (optional)
        emp_no (str): Employee number to filter chat history (optional)
    
    Returns:
        str: Formatted context string with previous conversations
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Build query based on parameters
        conditions = []
        params = []
        
        if exclude_chat_id:
            conditions.append("chat_id != ?")
            params.append(exclude_chat_id)
        
        if emp_no:
            conditions.append("emp_no = ?")
            params.append(emp_no)
        
        where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""
        
        # Use OFFSET/FETCH instead of LIMIT for SQL Server compatibility
        select_query = f"""
        SELECT chat_id, questions, response, created_at
        FROM chat_history
        {where_clause}
        ORDER BY created_at DESC
        OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY
        """
        
        params.append(limit)
        cursor.execute(select_query, tuple(params))
        
        rows = cursor.fetchall()
        
        if not rows:
            return ""
        
        # Reverse to get chronological order (oldest to newest)
        rows = list(reversed(rows))
        
        context = "=== PREVIOUS CONVERSATION CONTEXT ===\n\n"
        
        for idx, row in enumerate(rows, 1):
            chat_id = row[0]
            question = row[1]
            response = row[2]
            timestamp = row[3]
            
            context += f"Chat #{chat_id} - {timestamp.strftime('%Y-%m-%d %H:%M:%S')}\n"
            context += f"Q: {question}\n"
            context += f"A: {response[:500]}{'...' if len(response) > 500 else ''}\n"
            context += "-" * 60 + "\n\n"
        
        context += "=== END OF CONTEXT ===\n"
        context += "Use the above context to provide coherent and relevant answers.\n\n"
        
        return context
        
    except pyodbc.Error as e:
        logger.error(f"Error retrieving context chats: {e}")
        return ""
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def delete_all_chat_history():
    """
    Deletes all chat history from the database.
    
    Returns:
        bool: True if successful, False otherwise
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        delete_query = "DELETE FROM chat_history"
        cursor.execute(delete_query)
        conn.commit()
        
        logger.info("All chat history deleted successfully")
        return True
        
    except pyodbc.Error as e:
        logger.error(f"Error deleting all chat history: {e}")
        return False
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def delete_chat_by_id(chat_id):
    """
    Deletes a specific chat history entry by chat_id.
    
    Args:
        chat_id (int): The ID of the chat to delete
    
    Returns:
        bool: True if successful, False otherwise
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        delete_query = "DELETE FROM chat_history WHERE chat_id = ?"
        cursor.execute(delete_query, (chat_id,))
        conn.commit()
        
        logger.info(f"Chat history with ID {chat_id} deleted successfully")
        return True
        
    except pyodbc.Error as e:
        logger.error(f"Error deleting chat history with ID {chat_id}: {e}")
        return False
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


# ==================== CHAT SESSION FUNCTIONS ====================

def create_chat_session(emp_no, session_name=None):
    """
    Creates a new chat session for an employee.
    
    Args:
        emp_no (str): Employee number
        session_name (str): Optional session name (defaults to 'New Chat')
    
    Returns:
        int: The session_id of the created session, or None if failed
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        name = session_name if session_name else 'New Chat'
        
        insert_query = """
        INSERT INTO chat_sessions (emp_no, session_name, created_at, updated_at, is_active)
        VALUES (?, ?, GETDATE(), GETDATE(), TRUE)
        """
        
        cursor.execute(insert_query, (emp_no, name))
        # Get the inserted session_id using SQL Server's SCOPE_IDENTITY()
        cursor.execute("SELECT SCOPE_IDENTITY()")
        session_id = cursor.fetchone()[0]
        conn.commit()
        
        logger.info(f"Chat session created: session_id={session_id}, emp_no={emp_no}")
        return int(session_id) if session_id else None
        
    except pyodbc.Error as e:
        logger.error(f"Error creating chat session: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def get_user_sessions(emp_no, limit=20):
    """
    Retrieves chat sessions for an employee ordered by most recent.
    
    Args:
        emp_no (str): Employee number
        limit (int): Maximum number of sessions to retrieve
    
    Returns:
        list: List of session dictionaries with session_id, session_name, created_at, updated_at, preview
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Get sessions with a preview of the first message
        # SQL Server requires TOP on literal, so we'll build query dynamically.
        # to keep parameterization we use OFFSET/FETCH instead of TOP ?
        select_query = """
        SELECT
            s.session_id, 
            s.session_name, 
            s.created_at, 
            s.updated_at,
            (SELECT TOP 1 LEFT(question, 100) FROM chat_history WHERE session_id = s.session_id ORDER BY created_at ASC) as preview
        FROM chat_sessions s
        WHERE s.emp_no = ? AND s.is_active = 1
        ORDER BY s.updated_at DESC
        OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY
        """
        
        cursor.execute(select_query, (emp_no, limit))
        rows = cursor.fetchall()
        
        sessions = []
        for row in rows:
            sessions.append({
                'session_id': row[0],
                'session_name': row[1],
                'created_at': row[2],
                'updated_at': row[3],
                'preview': row[4] if row[4] else ''
            })
        
        return sessions
        
    except pyodbc.Error as e:
        logger.error(f"Error getting user sessions: {e}")
        return []
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def get_session_chats(session_id):
    """
    Retrieves all chats within a specific session.
    
    Args:
        session_id (int): The session ID
    
    Returns:
        list: List of chat dictionaries ordered by created_at (oldest first)
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        select_query = """
        SELECT chat_id, question, response, created_at, emp_no
        FROM chat_history
        WHERE session_id = ?
        ORDER BY created_at ASC
        """
        
        cursor.execute(select_query, (session_id,))
        rows = cursor.fetchall()
        
        chats = []
        for row in rows:
            chats.append({
                'chat_id': row[0],
                'question': row[1],
                'response': row[2],
                'created_at': row[3],
                'emp_no': row[4]
            })
        
        return chats
        
    except pyodbc.Error as e:
        logger.error(f"Error getting session chats: {e}")
        return []
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def update_session_name(session_id, new_name):
    """
    Updates the name of a chat session.
    
    Args:
        session_id (int): The session ID
        new_name (str): The new session name
    
    Returns:
        bool: True if successful, False otherwise
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        update_query = """
        UPDATE chat_sessions 
        SET session_name = ?, updated_at = GETDATE()
        WHERE session_id = ?
        """
        
        cursor.execute(update_query, (new_name, session_id))
        conn.commit()
        
        logger.info(f"Session {session_id} renamed to: {new_name}")
        return True
        
    except pyodbc.Error as e:
        logger.error(f"Error updating session name: {e}")
        return False
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def delete_session(session_id):
    """
    Soft-deletes a chat session by setting is_active to FALSE.
    
    Args:
        session_id (int): The session ID to delete
    
    Returns:
        bool: True if successful, False otherwise
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        update_query = """
        UPDATE chat_sessions 
        SET is_active = 0, updated_at = GETDATE()
        WHERE session_id = ?
        """
        
        cursor.execute(update_query, (session_id,))
        conn.commit()
        
        logger.info(f"Session {session_id} deleted (soft-delete)")
        return True
        
    except pyodbc.Error as e:
        logger.error(f"Error deleting session: {e}")
        return False
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def get_or_create_session(emp_no, auto_name=None):
    """
    Gets the most recent active session for an employee, or creates a new one.
    Used when user sends a message without specifying a session.
    
    Args:
        emp_no (str): Employee number
        auto_name (str): Optional auto-generated name for new session
    
    Returns:
        int: The session_id of the session
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Check if there's a recent session (within last 30 mins)
        select_query = """
        SELECT TOP 1 session_id
        FROM chat_sessions
        WHERE emp_no = ? AND is_active = 1
        AND DATEDIFF(MINUTE, updated_at, GETDATE()) < 30
        ORDER BY updated_at DESC
        """
        
        cursor.execute(select_query, (emp_no,))
        row = cursor.fetchone()
        
        if row:
            return row[0]
        
        # Create a new session
        cursor.close()
        conn.close()
        return create_chat_session(emp_no, auto_name)
        
    except pyodbc.Error as e:
        logger.error(f"Error in get_or_create_session: {e}")
        return None
    finally:
        try:
            if cursor:
                cursor.close()
            if conn:
                conn.close()
        except:
            pass


# ==================== AGENT TRAIL FUNCTIONS ====================

def save_agent_trail(chat_id, emp_no, agent_trail):
    """
    Saves the agent trail (process_flow) for a chat.
    
    Args:
        chat_id (int): The chat_id from chat_history table
        emp_no (str): Employee number
        agent_trail (list): List of {agent, action} dictionaries
    
    Returns:
        bool: True if successful, False otherwise
    """
    import json
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Convert agent_trail list to JSON string
        agent_trail_json = json.dumps(agent_trail)
        
        insert_query = """
        INSERT INTO agent_trail (chat_id, emp_no, agent_trail, created_at)
        VALUES (?, ?, ?, GETDATE())
        """
        
        cursor.execute(insert_query, (chat_id, emp_no, agent_trail_json))
        conn.commit()
        
        logger.info(f"Agent trail saved for chat_id: {chat_id}")
        return True
        
    except pyodbc.Error as e:
        logger.error(f"Error saving agent trail: {e}")
        return False
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def get_agent_trail_by_chat_id(chat_id):
    """
    Retrieves the agent trail for a specific chat.
    
    Args:
        chat_id (int): The chat_id to get trail for
    
    Returns:
        dict: Agent trail data with 'chat_id', 'emp_no', 'agent_trail', 'created_at'
              or None if not found
    """
    import json
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        select_query = """
        SELECT trail_id, chat_id, emp_no, agent_trail, created_at
        FROM agent_trail
        WHERE chat_id = ?
        """
        
        cursor.execute(select_query, (chat_id,))
        row = cursor.fetchone()
        
        if row:
            return {
                'trail_id': row[0],
                'chat_id': row[1],
                'emp_no': row[2],
                'agent_trail': json.loads(row[3]) if row[3] else [],
                'created_at': row[4]
            }
        
        return None
        
    except pyodbc.Error as e:
        logger.error(f"Error getting agent trail: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def search_employee_by_no_and_name(emp_no, emp_name):
    """
    Searches for an employee by employee number and name.
    Used for login verification. Also fetches employee email.
    
    Args:
        emp_no (str): Employee number
        emp_name (str): Employee name
    
    Returns:
        dict: Employee details if found, None otherwise
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Search for employee by number and name (case-insensitive)
        select_query = """
        SELECT emp_no, emp_name, manager, COALESCE(emp_email, '') as emp_email
        FROM employee_leave_summary
        WHERE emp_no = ? AND LOWER(emp_name) = LOWER(?)
        """
        
        cursor.execute(select_query, (emp_no, emp_name))
        row = cursor.fetchone()
        
        if row:
            emp_email = row[3] if row[3] else None
            return {
                'emp_no': row[0],
                'emp_name': row[1],
                'manager': row[2],
                'emp_email': emp_email
            }
        
        return None
        
    except pyodbc.Error as e:
        logger.error(f"Error searching employee: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def search_employee_by_email(email):
    """
    Searches for an employee by their email address.
    Used for Azure AD login verification.
    
    Args:
        email (str): Employee email address
    
    Returns:
        dict: Employee details if found, None otherwise
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Search for employee by email (case-insensitive)
        select_query = """
        SELECT emp_no, emp_name, manager, COALESCE(emp_email, '') as emp_email
        FROM employee_leave_summary
        WHERE LOWER(emp_email) = LOWER(?)
        """
        
        cursor.execute(select_query, (email,))
        row = cursor.fetchone()
        
        if row:
            return {
                'emp_no': row[0],
                'emp_name': row[1],
                'manager': row[2],
                'emp_email': row[3] if row[3] else email
            }
        
        return None
        
    except pyodbc.Error as e:
        logger.error(f"Error searching employee by email: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def initialize_new_employee_records(emp_no, emp_name, emp_email, gender='Male'):
    """
    Initializes leave summary and balance records for a new employee.
    This is triggered when a new employee logs in or views their dashboard for the first time.
    
    Args:
        emp_no (str): Employee number
        emp_name (str): Employee name
        emp_email (str): Employee email
        gender (str): 'Male' or 'Female' (default 'Male')
    
    Returns:
        bool: True if successful, False otherwise
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        print(f"[INIT-EMP] Initializing records for {emp_no} ({emp_name}, {gender})")
        
        # 1. Check/Insert into employee_leave_summary
        cursor.execute("SELECT 1 FROM employee_leave_summary WHERE emp_no = ?", (emp_no,))
        if not cursor.fetchone():
            insert_summary = """
            INSERT INTO employee_leave_summary (emp_no, emp_name, emp_email, emp_gender, created_date, updated_date)
            VALUES (?, ?, ?, ?, GETDATE(), GETDATE())
            """
            cursor.execute(insert_summary, (emp_no, emp_name, emp_email, gender))
            print(f"[INIT-EMP] Inserted into employee_leave_summary for {emp_no}")
        
        # 2. Get active leave types and their default policy counts
        policy_query = """
        SELECT lt.leave_type_id, lt.leave_code, ISNULL(lpc.leaves_per_year, 0) as leaves
        FROM leave_types lt
        LEFT JOIN leave_policy_configurations lpc ON lt.leave_type_id = lpc.leave_type_id
        WHERE lt.is_active = 1 
          AND (lpc.gender_applicability IS NULL OR lpc.gender_applicability = 'All' OR lpc.gender_applicability = ?)
        """
        cursor.execute(policy_query, (gender,))
        policies = cursor.fetchall()
        
        # 3. Insert into employee_leave_balance for each leave type
        for type_id, code, leaves in policies:
            cursor.execute("SELECT 1 FROM employee_leave_balance WHERE emp_no = ? AND leave_type_id = ?", (emp_no, type_id))
            if not cursor.fetchone():
                insert_balance = """
                INSERT INTO employee_leave_balance (emp_no, leave_type_id, allocated_leaves, used_leaves, carry_forward_leaves, created_at, updated_at)
                VALUES (?, ?, ?, 0, 0, GETDATE(), GETDATE())
                """
                cursor.execute(insert_balance, (emp_no, type_id, float(leaves)))
                print(f"[INIT-EMP] Inserted balance for {emp_no}, leave_type={code}, allocated={leaves}")
                
        conn.commit()
        logger.info(f"Initialized records for new employee: {emp_no}")
        return True
    except Exception as e:
        logger.error(f"Error initializing employee records for {emp_no}: {e}")
        print(f"[INIT-EMP] Error: {e}")
        if conn: conn.rollback()
        return False
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def get_employee_email_by_emp_no(emp_no):
    """
    Fetches the employee email from employee_leave_summary table by emp_no.
    
    Args:
        emp_no (str): Employee number
    
    Returns:
        str: Employee email if found, None otherwise
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        select_query = """
        SELECT COALESCE(emp_email, '') as emp_email
        FROM employee_leave_summary
        WHERE emp_no = ?
        """
        
        cursor.execute(select_query, (emp_no,))
        row = cursor.fetchone()
        
        if row and row[0]:
            return row[0]
        
        return None
        
    except pyodbc.Error as e:
        logger.error(f"Error fetching employee email: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def get_manager_email_by_name(manager_name):
    """
    Fetches the manager's email by looking up the manager as an employee in the database.
    Since managers are also employees, we can find their email in the employee_leave_summary table.
    
    Args:
        manager_name (str): Manager's name
    
    Returns:
        str: Manager's email if found, empty string otherwise
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Look up manager as an employee to get their email
        select_query = """
        SELECT TOP 1 COALESCE(emp_email, '') as emp_email
        FROM employee_leave_summary
        WHERE LOWER(emp_name) = LOWER(?)
        """
        
        cursor.execute(select_query, (manager_name,))
        row = cursor.fetchone()
        
        if row and row[0]:
            print(f"[DB] Found manager email for {manager_name}: {row[0]}")
            return row[0]
        
        logger.warning(f"Manager email not found for: {manager_name}")
        print(f"[DB] Manager email not found for: {manager_name}")
        return ''
        
    except pyodbc.Error as e:
        logger.error(f"Error fetching manager email: {e}")
        print(f"[DB] Error fetching manager email: {e}")
        return ''
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


# ==================== LEAVE APPLICATION FUNCTIONS ====================

def get_employee_leave_summary(emp_no):
    """
    Fetches the leave balance summary for an employee.
    
    Args:
        emp_no (str): Employee number
    
    Returns:
        dict: Leave balances and employee details including gender
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # New query joining employee_leave_summary, leave_types and employee_leave_balance
        select_query = """
        SELECT 
            els.emp_no, 
            els.emp_name, 
            els.manager, 
            COALESCE(els.emp_gender, 'Male') as gender,
            lt.leave_code, 
            lt.leave_name,
            ISNULL(elb.allocated_leaves, 0) + ISNULL(elb.carry_forward_leaves, 0) as allocated,
            ISNULL(elb.used_leaves, 0) as used
        FROM employee_leave_summary els
        JOIN employee_leave_balance elb ON CAST(els.emp_no AS NVARCHAR) = elb.emp_no
        JOIN leave_types lt ON elb.leave_type_id = lt.leave_type_id
        WHERE CAST(els.emp_no AS NVARCHAR) = ? AND lt.is_active = 1
        """
        
        cursor.execute(select_query, (emp_no,))
        rows = cursor.fetchall()
        
        if rows:
            # The first few columns are same for all rows (basic info)
            emp_id = rows[0][0]
            emp_name = rows[0][1]
            manager = rows[0][2]
            gender = rows[0][3]
            
            allocated = {}
            consumed = {}
            remaining = {}
            leave_names = {}
            
            for row in rows:
                code = row[4]
                name = row[5]
                
                # Use float to handle potential decimal values from DB
                alloc_val = float(row[6])
                cons_val = float(row[7])
                
                allocated[code] = alloc_val
                consumed[code] = cons_val
                remaining[code] = alloc_val - cons_val
                leave_names[code] = name

            return {
                'emp_no': str(emp_id),
                'emp_name': emp_name,
                'manager': manager,
                'gender': gender,
                'consumed': consumed,
                'allocated': allocated,
                'remaining': remaining,
                'leave_names': leave_names
            }
        
        return None
        
    except Exception as e:
        logger.error(f"Error getting leave summary for {emp_no}: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def submit_leave_application(emp_no, emp_name, manager, leave_type, date_from, date_to, 
                            num_days, reason, remaining_leaves, email_html=None, status=None):
    """
    Submits a leave application and returns the application ID and token.
    
    Args:
        emp_no (str): Employee number
        emp_name (str): Employee name
        manager (str): Manager name
        leave_type (str): Type of leave (CL, SL, EL, OH, ML, PL)
        date_from (str): Start date (YYYY-MM-DD)
        date_to (str): End date (YYYY-MM-DD)
        num_days (float): Number of days
        reason (str): Reason for leave
        remaining_leaves (dict): Current leave balances
        email_html (str): Optional custom HTML for notification
        status (str): Optional status override (e.g. 'Pending Admin')
    
    Returns:
        dict: Application details including ID and approval token
    """
    cursor = None
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Validate and convert dates to YYYY-MM-DD format
        try:
            datetime.strptime(date_from, '%Y-%m-%d')
            datetime.strptime(date_to, '%Y-%m-%d')
            date_from_str = date_from
            date_to_str = date_to
        except ValueError as e:
            logger.error(f"Date parsing error: {e}")
            print(f"[DB] âŒ Date parsing error: {e}")
            return None
        
        # Generate unique token for email approval
        approval_token = str(uuid.uuid4())
        token_expiry = datetime.now() + timedelta(days=7)
        
        # Map remaining leaves to columns
        remaining_cl = remaining_leaves.get('CL', 0)
        remaining_sl = remaining_leaves.get('SL', 0)
        remaining_el = remaining_leaves.get('EL', 0)
        remaining_oh = remaining_leaves.get('OH', 0)
        remaining_ml = remaining_leaves.get('ML', 0)
        remaining_pl = remaining_leaves.get('PL', 0)
        
        print(f"[DB] Inserting leave application: emp_no={emp_no}, leave_type={leave_type}, date_from={date_from_str}, date_to={date_to_str}")
        
        # For SQL Server use OUTPUT clause instead of RETURNING
        insert_query = """
        INSERT INTO leave_applications_details
        (emp_no, employee_name, manager, manager_email, leave_type, no_of_days,
         date_from, date_to, applied_date, reason, status,
         email_approval_token, token_expiry,
         remaining_cl, remaining_sl, remaining_el, remaining_oh, remaining_ml, remaining_pl)
        OUTPUT INSERTED.application_id
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        
        # Fetch manager email from database instead of hardcoded dictionary
        manager_email = get_manager_email_by_name(manager)
        if not manager_email:
            logger.warning(f"Could not find email for manager: {manager}")
            print(f"[DB] Warning: Manager email not found for {manager}, leave application will proceed but email notification may fail")
        
        # Determine initial status
        final_status = status if status else 'Pending Manager Approval'
        
        print(f"[DB] Query parameters: {[emp_no, emp_name, manager, manager_email, leave_type, num_days, date_from_str, date_to_str, datetime.now(), reason, final_status, approval_token, token_expiry, remaining_cl, remaining_sl, remaining_el, remaining_oh, remaining_ml, remaining_pl]}")
        
        cursor.execute(insert_query, (
            emp_no, emp_name, manager, manager_email, leave_type, num_days,
            date_from_str, date_to_str, datetime.now(), reason, final_status,
            approval_token, token_expiry,
            remaining_cl, remaining_sl, remaining_el, remaining_oh, remaining_ml, remaining_pl
        ))
        
        row = cursor.fetchone()
        app_id = row[0] if row else None
        conn.commit()
        print("[DB] Commit successful")
        
        if app_id:
            print(f"[DB]  Leave application inserted with ID: {app_id}")
            logger.info(f"Leave application submitted: {app_id}")
        else:
            logger.warning("Leave application insert returned no application_id")
        
        return {
            'application_id': app_id,
            'approval_token': approval_token,
            'status': final_status,
            'manager': manager,
            'manager_email': manager_email
        }
        
    except pyodbc.Error as e:
        print(f"[DB] SQL Error in submit_leave_application: {e}")
        logger.error(f"Error submitting leave application: {e}")
        return None
    except Exception as e:
        print(f"[DB] âŒ General Error in submit_leave_application: {e}")
        import traceback
        traceback.print_exc()
        logger.error(f"Error submitting leave application: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def send_leave_application_email(app_id, emp_name, emp_no, manager, manager_email, 
                                leave_type, date_from, date_to, reason, remaining_leaves, 
                                approval_token, access_token='', email_html=None, employee_email=None):
    """
    Sends leave application email to manager with approval links via Microsoft Graph API.
    
    Email Flow:
    - Uses Microsoft Graph API with user's delegated access_token
    - Falls back to client credentials flow if no user token provided
    - To: Manager's email
    - CC: CC_EMAIL for audit trail
    
    Args:
        app_id (int): Application ID
        emp_name (str): Employee name
        emp_no (str): Employee number
        manager (str): Manager name
        manager_email (str): Manager email
        leave_type (str): Type of leave
        date_from (str): Start date
        date_to (str): End date
        reason (str): Reason for leave
        remaining_leaves (dict): Current leave balances
        approval_token (str): Unique approval token
        access_token (str): Microsoft Graph API access token (user delegated)
        email_html (str): Optional custom HTML from frontend
        employee_email (str): Employee's email for display
    
    Returns:
        dict: Contains success status and email details
    """
    try:
        # Build approval and decline links
        api_base_url = os.getenv('ACTIONABLE_MESSAGE_API_BASE_URL', 'http://localhost:5000')
        
        approve_link = f"{api_base_url}/api/leave-action?id={app_id}&token={approval_token}&action=approve"
        decline_link = f"{api_base_url}/api/leave-action?id={app_id}&token={approval_token}&action=reject"
        
        # Build email subject
        email_subject = f'Leave Application Approval Required - {emp_name} ({emp_no})'
        
        if email_html:
            print(f"[EMAIL] Using frontend-provided HTML template")
            email_html = email_html.replace('{{APPROVE_URL}}', approve_link)
            email_html = email_html.replace('{{REJECT_URL}}', decline_link)
            final_email_html = email_html
        else:
            print(f"[EMAIL] Using default backend HTML template")
            final_email_html = f"""
            <!DOCTYPE html>
            <html>
            <head>
                <meta charset="UTF-8">
                <meta name="viewport" content="width=device-width, initial-scale=1.0">
                <title>Leave Application Approval Required</title>
            </head>
            <body style="margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; background-color: #f5f7fa; line-height: 1.6;">
                <div style="max-width: 600px; margin: 40px auto; background-color: #ffffff; border-radius: 12px; box-shadow: 0 4px 6px rgba(0, 0, 0, 0.1); overflow: hidden;">
                    
                    <!-- Header -->
                    <div style="background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); padding: 32px 24px; text-align: center;">
                        <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 600; letter-spacing: -0.5px;">
                            Leave Application Approval Required
                        </h1>
                        <p style="margin: 8px 0 0 0; color: rgba(255, 255, 255, 0.9); font-size: 14px;">
                            {emp_name} ({emp_no})
                        </p>
                    </div>
                    
                    <!-- Content -->
                    <div style="padding: 32px 24px;">
                        
                        <!-- Employee Details Card -->
                        <div style="background: linear-gradient(135deg, #f5f7fa 0%, #c3cfe2 100%); border-radius: 8px; padding: 20px; margin-bottom: 24px;">
                            <h2 style="margin: 0 0 16px 0; color: #2d3748; font-size: 16px; font-weight: 600;">Employee Details</h2>
                            <table style="width: 100%; border-collapse: collapse;">
                                <tr>
                                    <td style="padding: 8px 0; color: #718096; font-size: 14px; width: 40%;">Name:</td>
                                    <td style="padding: 8px 0; color: #2d3748; font-size: 14px; font-weight: 500;">{emp_name}</td>
                                </tr>
                                <tr>
                                    <td style="padding: 8px 0; color: #718096; font-size: 14px;">Employee ID:</td>
                                    <td style="padding: 8px 0; color: #2d3748; font-size: 14px; font-weight: 500;">{emp_no}</td>
                                </tr>
                            </table>
                        </div>
                        
                        <!-- Leave Request Card -->
                        <div style="background: linear-gradient(135deg, #ffecd2 0%, #fcb69f 100%); border-radius: 8px; padding: 20px; margin-bottom: 24px; border-left: 4px solid #f6ad55;">
                            <h2 style="margin: 0 0 16px 0; color: #2d3748; font-size: 16px; font-weight: 600;">Leave Request Details</h2>
                            <table style="width: 100%; border-collapse: collapse;">
                                <tr>
                                    <td style="padding: 8px 0; color: #744210; font-size: 14px; width: 40%;">Leave Type:</td>
                                    <td style="padding: 8px 0; color: #2d3748; font-size: 14px; font-weight: 600;">{leave_type}</td>
                                </tr>
                                <tr>
                                    <td style="padding: 8px 0; color: #744210; font-size: 14px;">From Date:</td>
                                    <td style="padding: 8px 0; color: #2d3748; font-size: 14px; font-weight: 500;">{date_from}</td>
                                </tr>
                                <tr>
                                    <td style="padding: 8px 0; color: #744210; font-size: 14px;">To Date:</td>
                                    <td style="padding: 8px 0; color: #2d3748; font-size: 14px; font-weight: 500;">{date_to}</td>
                                </tr>
                                <tr>
                                    <td style="padding: 8px 0; color: #744210; font-size: 14px; vertical-align: top;">Reason:</td>
                                    <td style="padding: 8px 0; color: #2d3748; font-size: 14px;">{reason}</td>
                                </tr>
                            </table>
                        </div>
                        
                        <!-- Leave Balance Card -->
                        <div style="background: linear-gradient(135deg, #e0f7fa 0%, #b2ebf2 100%); border-radius: 8px; padding: 20px; margin-bottom: 32px;">
                            <h2 style="margin: 0 0 16px 0; color: #2d3748; font-size: 16px; font-weight: 600;">Current Leave Balance</h2>
                            <table style="width: 100%; border-collapse: collapse; background-color: rgba(255, 255, 255, 0.7); border-radius: 6px; overflow: hidden;">
                                <thead>
                                    <tr style="background-color: rgba(0, 172, 193, 0.15);">
                                        <th style="padding: 12px; text-align: left; color: #006064; font-size: 13px; font-weight: 600;">Leave Type</th>
                                        <th style="padding: 12px; text-align: right; color: #006064; font-size: 13px; font-weight: 600;">Remaining Days</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    <tr style="border-bottom: 1px solid rgba(0, 172, 193, 0.1);">
                                        <td style="padding: 12px; color: #2d3748; font-size: 14px;">Casual Leave (CL)</td>
                                        <td style="padding: 12px; text-align: right; color: #2d3748; font-size: 14px; font-weight: 600;">{remaining_leaves.get('CL', 0)}</td>
                                    </tr>
                                    <tr style="border-bottom: 1px solid rgba(0, 172, 193, 0.1);">
                                        <td style="padding: 12px; color: #2d3748; font-size: 14px;">Sick Leave (SL)</td>
                                        <td style="padding: 12px; text-align: right; color: #2d3748; font-size: 14px; font-weight: 600;">{remaining_leaves.get('SL', 0)}</td>
                                    </tr>
                                    <tr style="border-bottom: 1px solid rgba(0, 172, 193, 0.1);">
                                        <td style="padding: 12px; color: #2d3748; font-size: 14px;">Earned Leave (EL)</td>
                                        <td style="padding: 12px; text-align: right; color: #2d3748; font-size: 14px; font-weight: 600;">{remaining_leaves.get('EL', 0)}</td>
                                    </tr>
                                    <tr style="border-bottom: 1px solid rgba(0, 172, 193, 0.1);">
                                        <td style="padding: 12px; color: #2d3748; font-size: 14px;">Optional Holiday (OH)</td>
                                        <td style="padding: 12px; text-align: right; color: #2d3748; font-size: 14px; font-weight: 600;">{remaining_leaves.get('OH', 0)}</td>
                                    </tr>
                                    <tr style="border-bottom: 1px solid rgba(0, 172, 193, 0.1);">
                                        <td style="padding: 12px; color: #2d3748; font-size: 14px;">Maternity Leave (ML)</td>
                                        <td style="padding: 12px; text-align: right; color: #2d3748; font-size: 14px; font-weight: 600;">{remaining_leaves.get('ML', 0)}</td>
                                    </tr>
                                    <tr>
                                        <td style="padding: 12px; color: #2d3748; font-size: 14px;">Paternity Leave (PL)</td>
                                        <td style="padding: 12px; text-align: right; color: #2d3748; font-size: 14px; font-weight: 600;">{remaining_leaves.get('PL', 0)}</td>
                                    </tr>
                                </tbody>
                            </table>
                        </div>
                        
                        <!-- Action Buttons -->
                        <div style="text-align: center; margin-bottom: 24px;">
                            <p style="color: #2d3748; font-size: 16px; font-weight: 600; margin: 0 0 20px 0;">
                                Please take action on this request:
                            </p>
                            <div style="display: inline-block;">
                                <a href="{approve_link}" style="display: inline-block; padding: 14px 32px; margin: 0 8px; background: linear-gradient(135deg, #48bb78 0%, #38a169 100%); color: #ffffff; text-decoration: none; border-radius: 8px; font-weight: 600; font-size: 14px; letter-spacing: 0.5px; box-shadow: 0 2px 4px rgba(72, 187, 120, 0.3);">
                                    APPROVE
                                </a>
                                <a href="{decline_link}" style="display: inline-block; padding: 14px 32px; margin: 0 8px; background: linear-gradient(135deg, #f56565 0%, #e53e3e 100%); color: #ffffff; text-decoration: none; border-radius: 8px; font-weight: 600; font-size: 14px; letter-spacing: 0.5px; box-shadow: 0 2px 4px rgba(245, 101, 101, 0.3);">
                                    REJECT
                                </a>
                            </div>
                        </div>
                        
                        <!-- Important Note -->
                        <div style="background-color: #fffbeb; border-left: 4px solid #f59e0b; border-radius: 8px; padding: 16px; margin-bottom: 24px;">
                            <p style="margin: 0; color: #92400e; font-size: 13px; line-height: 1.6;">
                                <strong style="color: #78350f;">Note:</strong> These approval links are valid for 7 days.
                            </p>
                        </div>
                        
                    </div>
                    
                    <!-- Footer -->
                    <div style="background-color: #f7fafc; border-top: 1px solid #e2e8f0; padding: 24px; text-align: center;">
                        <p style="margin: 0 0 8px 0; color: #718096; font-size: 12px; line-height: 1.5;">
                            This is an automated message from <strong style="color: #2d3748;">DataSturdy Employee Assistant</strong>.<br>
                            Please do not reply to this email.
                        </p>
                        <p style="margin: 0; color: #a0aec0; font-size: 11px;">
                            DataSturdy Consulting - HR Management System
                        </p>
                    </div>
                    
                </div>
            </body>
        </html>
        """
        
        # Determine which Graph API method to use
        if access_token:
            # User delegated token - send from user's own Outlook account
            print(f"[EMAIL] Sending via Graph API (user delegated) to {manager_email}")
            success = send_email_via_graph(
                access_token=access_token,
                sender_email=employee_email or '',
                to_email=manager_email,
                cc_email=CC_EMAIL,
                subject=email_subject,
                html_body=final_email_html,
                use_client_credentials=False
            )
        else:
            # No user token - use client credentials flow
            print(f"[EMAIL] No user token, using client credentials flow...")
            app_token = get_graph_token_client_credentials()
            if not app_token:
                logger.error("Failed to get client credentials token for email")
                return {
                    'success': False,
                    'error': 'Could not obtain Graph API token. Check Azure AD configuration.',
                    'manager_email': manager_email
                }
            
            sender = employee_email or SYSTEM_SENDER_EMAIL
            print(f"[EMAIL] Sending via Graph API (client credentials) from {sender} to {manager_email}")
            success = send_email_via_graph(
                access_token=app_token,
                sender_email=sender,
                to_email=manager_email,
                cc_email=CC_EMAIL,
                subject=email_subject,
                html_body=final_email_html,
                use_client_credentials=True
            )
        
        if success:
            return {
                'success': True,
                'message': f'Leave approval request sent to {manager}',
                'manager_email': manager_email,
                'sender_email': employee_email or SYSTEM_SENDER_EMAIL,
                'cc_email': CC_EMAIL,
                'approve_link': approve_link,
                'decline_link': decline_link,
                'method': 'graph_api'
            }
        else:
            return {
                'success': False,
                'error': 'Failed to send email via Microsoft Graph API',
                'manager_email': manager_email
            }
        
    except Exception as e:
        logger.error(f"Error sending leave application email: {e}")
        print(f"[EMAIL] Error: {e}")
        return {
            'success': False,
            'error': str(e),
            'manager_email': manager_email
        }


def send_leave_status_email(emp_email, emp_name, status, date_from, date_to, manager_name):
    """
    Sends a notification email to the employee about the status of their leave request.
    Uses Azure AD Client Credentials flow via Microsoft Graph API.
    """
    try:
        subject = f"Leave Request {status}"
        
        html_body = f"""
        <html>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
            <h2 style="color: {'#2563EB' if status == 'Approved' else '#DC2626'};">Leave Request {status}</h2>
            <p>Hello <strong>{emp_name}</strong>,</p>
            <p>Your leave request for <strong>{date_from}</strong> to <strong>{date_to}</strong> has been <strong>{status.lower()}</strong> by {manager_name}.</p>
            <br>
            <p>Best regards,<br>DataSturdy Employee Assistant</p>
        </body>
        </html>
        """
        
        # Get app-level token via client credentials flow
        app_token = get_graph_token_client_credentials()
        if not app_token:
            print(f"[EMAIL] Failed to get Graph API token for status notification")
            return False
        
        print(f"[EMAIL] Sending {status} notification to {emp_email} via Graph API")
        
        success = send_email_via_graph(
            access_token=app_token,
            sender_email=SYSTEM_SENDER_EMAIL,
            to_email=emp_email,
            cc_email=None,
            subject=subject,
            html_body=html_body,
            use_client_credentials=True
        )
        
        if success:
            print(f"[EMAIL] Notification sent successfully.")
        return success
        
    except Exception as e:
        print(f"[EMAIL] Failed to send notification email: {e}")
        return False


def send_approval_rejection_email(emp_name, emp_no, employee_email, manager_name, leave_type,
                                  date_from, date_to, status, comments=None, manager_email=None):
    """
    Sends approval or rejection response email to the employee via Microsoft Graph API.
    Uses Azure AD Client Credentials flow (no user token available at this point).

    Email Flow:
    - From: SYSTEM_SENDER_EMAIL (via client credentials)
    - To: Employee's email
    - CC: CC_EMAIL for audit trail

    Args:
        emp_name (str): Employee full name
        emp_no (str): Employee number
        employee_email (str): Employee's work email address
        manager_name (str): Manager who actioned the request
        leave_type (str): Type of leave (CL, SL, EL, etc.)
        date_from (str): Leave start date
        date_to (str): Leave end date
        status (str): 'Approved' or 'Rejected'
        comments (str): Optional comment from manager (shown prominently in email)
    """
    try:
        if not employee_email:
            logger.error(f"Employee email not found for emp_no: {emp_no}")
            return {
                'success': False,
                'error': 'Employee email not found in database'
            }

        # Determine styling based on status
        if status == 'Approved':
            header_gradient  = 'linear-gradient(135deg, #43a047 0%, #2e7d32 100%)'
            badge_color      = '#2e7d32'
            badge_bg         = '#e8f5e9'
            status_label     = 'APPROVED'
            status_icon      = '#10003;'
            next_step        = 'You can now proceed with your leave plans. Enjoy your time off!'
        else:
            header_gradient  = 'linear-gradient(135deg, #e53935 0%, #b71c1c 100%)'
            badge_color      = '#b71c1c'
            badge_bg         = '#ffebee'
            status_label     = 'REJECTED'
            status_icon      = '&#10007;'
            next_step        = 'Please reach out to your manager for further clarification or to discuss next steps.'

        email_subject = f'Leave Application {status_label} \u2013 {leave_type} ({date_from})'
        review_date   = datetime.now().strftime('%d %b %Y, %H:%M')

        # ---- Comment block (only rendered when manager provided a comment) ----
        comment_block = ''
        if comments and comments.strip():
            comment_block = f"""
                    <!-- Manager Comment -->
                    <div style="background-color: #fffde7; border-left: 4px solid #f9a825;
                                border-radius: 0 8px 8px 0; padding: 18px 20px; margin-bottom: 20px;">
                        <p style="margin: 0 0 6px 0; font-size: 13px; font-weight: 700;
                                   color: #795548; letter-spacing: 0.5px; text-transform: uppercase;">
                            #128172; Manager&rsquo;s Comment
                        </p>
                        <p style="margin: 0; font-size: 15px; color: #4e342e; line-height: 1.6;">
                            {comments}
                        </p>
                    </div>"""

        email_html = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>Leave Application {status_label}</title>
        </head>
        <body style="margin:0; padding:0; background-color:#f5f7fa;
                     font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;">

            <div style="max-width:600px; margin:40px auto; background-color:#ffffff;
                        border-radius:12px; box-shadow:0 4px 12px rgba(0,0,0,0.1); overflow:hidden;">

                <!-- Header -->
                <div style="background:{header_gradient}; padding:32px 24px; text-align:center;">
                    <div style="width:56px; height:56px; border-radius:50%; background:rgba(255,255,255,0.25);
                                margin:0 auto 14px; display:flex; align-items:center; justify-content:center;
                                font-size:28px; color:#ffffff;">
                        {status_icon}
                    </div>
                    <h1 style="margin:0; color:#ffffff; font-size:22px; font-weight:700; letter-spacing:-0.3px;">
                        Leave Request {status_label}
                    </h1>
                    <p style="margin:8px 0 0; color:rgba(255,255,255,0.85); font-size:14px;">
                        {emp_name} &bull; {emp_no}
                    </p>
                </div>

                <!-- Body -->
                <div style="padding:28px 24px;">

                    <!-- Status Badge -->
                    <div style="background:{badge_bg}; border-radius:8px; padding:16px 20px;
                                margin-bottom:20px; display:flex; align-items:center;">
                        <span style="display:inline-block; background:{badge_color}; color:#ffffff;
                                     font-weight:700; font-size:13px; letter-spacing:1px;
                                     padding:4px 14px; border-radius:20px; margin-right:12px;">
                            {status_label}
                        </span>
                        <span style="color:#555; font-size:14px;">
                            Reviewed by <strong>{manager_name}</strong> on {review_date}
                        </span>
                    </div>

                    <!-- Leave Details -->
                    <div style="background:linear-gradient(135deg,#e3f2fd 0%,#bbdefb 100%);
                                border-radius:8px; padding:20px; margin-bottom:20px;
                                border-left:4px solid #1565c0;">
                        <p style="margin:0 0 12px; font-size:14px; font-weight:700;
                                   color:#0d47a1; text-transform:uppercase; letter-spacing:0.5px;">
                            #128197; Leave Details
                        </p>
                        <table style="width:100%; border-collapse:collapse;">
                            <tr>
                                <td style="padding:7px 0; color:#546e7a; font-size:14px; width:38%;">Leave Type</td>
                                <td style="padding:7px 0; color:#1a237e; font-size:14px; font-weight:600;">{leave_type}</td>
                            </tr>
                            <tr>
                                <td style="padding:7px 0; color:#546e7a; font-size:14px;">From Date</td>
                                <td style="padding:7px 0; color:#1a237e; font-size:14px; font-weight:600;">{date_from}</td>
                            </tr>
                            <tr>
                                <td style="padding:7px 0; color:#546e7a; font-size:14px;">To Date</td>
                                <td style="padding:7px 0; color:#1a237e; font-size:14px; font-weight:600;">{date_to}</td>
                            </tr>
                        </table>
                    </div>

                    {comment_block}

                    <!-- Next Steps -->
                    <div style="background:{badge_bg}; border-radius:8px; padding:16px 20px;
                                margin-bottom:20px;">
                        <p style="margin:0; color:{badge_color}; font-size:14px; line-height:1.6;">
                            <strong>Next Steps:</strong> {next_step}
                        </p>
                    </div>

                </div>

                <!-- Footer -->
                <div style="background-color:#f7fafc; border-top:1px solid #e2e8f0;
                            padding:20px 24px; text-align:center;">
                    <p style="margin:0 0 4px; color:#718096; font-size:12px;">
                        This is an automated message from
                        <strong style="color:#2d3748;">DataSturdy Employee Assistant</strong>.
                    </p>
                    <p style="margin:0; color:#a0aec0; font-size:11px;">
                        DataSturdy Consulting &mdash; HR Management System
                    </p>
                </div>

            </div>
        </body>
        </html>
        """
        
        # Get app-level token via client credentials flow
        app_token = get_graph_token_client_credentials()
        if not app_token:
            logger.error("Failed to get Graph API token for approval/rejection email")
            return {
                'success': False,
                'error': 'Could not obtain Graph API token. Check Azure AD configuration.'
            }

        # Determine sender: prefer manager_email (already has a licensed mailbox),
        # fall back to SYSTEM_SENDER_EMAIL
        sender = manager_email if manager_email else SYSTEM_SENDER_EMAIL
        print(f"[EMAIL] Sending {status_label} notification from {sender} to {employee_email} via Graph API")
        
        success = send_email_via_graph(
            access_token=app_token,
            sender_email=sender,
            to_email=employee_email,
            cc_email=CC_EMAIL,
            subject=email_subject,
            html_body=email_html,
            use_client_credentials=True
        )
        
        if success:
            logger.info(f"{status_label} email sent to {employee_email}")
            print(f"[EMAIL] {status_label} notification sent successfully")
            
            return {
                'success': True,
                'message': f'{status_label} notification sent to {emp_name}',
                'employee_email': employee_email,
                'sender_email': SYSTEM_SENDER_EMAIL,
                'cc_email': CC_EMAIL,
                'status': status
            }
        else:
            return {
                'success': False,
                'error': 'Failed to send email via Microsoft Graph API',
                'employee_email': employee_email
            }
        
    except Exception as e:
        logger.error(f"Error preparing {status} email: {e}")
        print(f"[EMAIL] Error: {e}")
        return {
            'success': False,
            'error': str(e)
        }



def get_leave_application_by_token(app_id, token):
    """
    Retrieves leave application details for token validation.
    
    Args:
        app_id (int): Application ID
        token (str): Approval token
    
    Returns:
        dict: Application details if token is valid
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        select_query = """
        SELECT application_id, emp_no, employee_name, manager, leave_type_id, 
               date_from, date_to, reason, status, email_approval_token, token_expiry, no_of_days,
               manager_email
        FROM leave_applications_details
        WHERE application_id = ? AND email_approval_token = ?
        """
        
        cursor.execute(select_query, (app_id, token))
        row = cursor.fetchone()
        
        if row:
            token_expiry = row[10]
            # Check if token is still valid
            if isinstance(token_expiry, str):
                token_expiry = datetime.fromisoformat(token_expiry)
            
            if datetime.now() > token_expiry:
                return None  # Token expired
            
            return {
                'application_id': row[0],
                'emp_no': row[1],
                'emp_name': row[2],
                'manager': row[3],
                'leave_type': row[4],
                'date_from': row[5],
                'date_to': row[6],
                'reason': row[7],
                'status': row[8],
                'token': row[9],
                'num_days': row[11],
                'manager_email': row[12]
            }
        
        return None
        
    except pyodbc.Error as e:
        logger.error(f"Error getting leave application: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def update_leave_application_status(app_id, token, new_status, approved_by=None, comments=None):
    """
    Updates the status of a leave application (Approve or Decline).
    
    Args:
        app_id (int): Application ID
        token (str): Approval token (for verification)
        new_status (str): New status ('Approved' or 'Rejected')
        approved_by (str): Name of the manager approving
        comments (str): Comments from manager
    
    Returns:
        bool: True if successful
    """
    conn = None
    cursor = None
    try:
        # Validate token first
        app = get_leave_application_by_token(app_id, token)
        if not app:
            logger.error(f"Invalid or expired token for application {app_id}")
            return False
        
        conn = get_connection()
        cursor = conn.cursor()
        
        if new_status == 'Approved':
            # 1. Update leave_applications_details status
            update_query = """
            UPDATE leave_applications_details
            SET status = ?, approval_date = GETDATE(), approved_by = ?, 
                approval_comments = ?, updated_date = GETDATE()
            WHERE application_id = ?
            """
            cursor.execute(update_query, (new_status, approved_by or app['manager'], comments, app_id))
            
            # 2. Update employee_leave_balance (Increment used_leaves)
            leave_type_id = app['leave_type']
            num_days = app.get('num_days', 0)
            
            if not num_days:
                try:
                    d1 = datetime.strptime(str(app['date_from']), '%Y-%m-%d')
                    d2 = datetime.strptime(str(app['date_to']), '%Y-%m-%d')
                    num_days = (d2 - d1).days + 1
                except:
                    num_days = 0
            
            if num_days > 0:
                print(f"[DB] Updating leave balance: Increasing used_leaves by {num_days} for Emp {app['emp_no']} and leave_type_id {leave_type_id}")
                balance_update_query = """
                UPDATE employee_leave_balance
                SET used_leaves = ISNULL(used_leaves, 0) + ?
                WHERE emp_no = ? AND leave_type_id = ?
                """
                cursor.execute(balance_update_query, (num_days, str(app['emp_no']), leave_type_id))
        
        elif new_status == 'Rejected':
            update_query = """
            UPDATE leave_applications_details
            SET status = ?, rejection_date = GETDATE(), rejection_reason = ?, 
                updated_date = GETDATE()
            WHERE application_id = ?
            """
            cursor.execute(update_query, (new_status, comments, app_id))
        
        conn.commit()
        logger.info(f"Leave application {app_id} status updated to {new_status}")
        return True
        
    except pyodbc.Error as e:
        logger.error(f"Error updating leave application: {e}")
        return False
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


# ==================== HOLIDAY FUNCTIONS ====================

def get_holidays(holiday_type=None):
    """
    Fetches holidays from the `holidays` table in Supabase.

    Args:
        holiday_type (str): Optional filter – 'company' or 'optional'.
                            If None, returns all holidays split into both dicts.

    Returns:
        tuple: (company_holidays, optional_holidays)
               Each is a dict keyed by 'YYYY-MM-DD' ->
               {'name': str, 'day': str}
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        if holiday_type == 'company':
            query = """
            SELECT holiday_date, holiday_name, day_name
            FROM holidays
            WHERE is_optional = 0
            ORDER BY holiday_date
            """
            cursor.execute(query)
        elif holiday_type == 'optional':
            query = """
            SELECT holiday_date, holiday_name, day_name
            FROM holidays
            WHERE is_optional = 1
            ORDER BY holiday_date
            """
            cursor.execute(query)
        else:
            query = """
            SELECT holiday_date, holiday_name, day_name, is_optional
            FROM holidays
            ORDER BY holiday_date
            """
            cursor.execute(query)

        rows = cursor.fetchall()

        company_holidays = {}
        optional_holidays = {}

        for row in rows:
            date_obj = row[0]
            # holiday_date may come back as a date or string
            if hasattr(date_obj, 'strftime'):
                date_str = date_obj.strftime('%Y-%m-%d')
            else:
                date_str = str(date_obj)[:10]

            holiday_name = row[1]
            day_name = row[2]

            entry = {'name': holiday_name, 'day': day_name}

            if holiday_type == 'company':
                company_holidays[date_str] = entry
            elif holiday_type == 'optional':
                optional_holidays[date_str] = entry
            else:
                is_optional = row[3]
                if is_optional:
                    optional_holidays[date_str] = entry
                else:
                    company_holidays[date_str] = entry

        logger.info(f"Loaded {len(company_holidays)} company holidays, {len(optional_holidays)} optional holidays from DB")
        return company_holidays, optional_holidays

    except pyodbc.Error as e:
        logger.error(f"Error fetching holidays: {e}")
        return {}, {}
    except Exception as e:
        logger.error(f"Unexpected error fetching holidays: {e}")
        return {}, {}
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


# ==================== LEAVE HISTORY FUNCTIONS ====================

def get_leave_history(emp_no):
    """
    Fetches the full leave application history for an employee (current calendar year).

    Returns each record in dashboard-spec shape:
        application_id, leave_type, date_from, date_to, num_days,
        reason, status (normalised), applied_on, actioned_by, comments

    Status normalisation:
        'Pending Manager Approval' → 'Pending'
        'Approved', 'Rejected', 'Cancelled' kept as-is.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        select_query = """
        SELECT 
            la.application_id, 
            lt.leave_name as leave_type, 
            la.date_from, 
            la.date_to, 
            la.no_of_days as num_days, 
            la.reason, 
            la.status, 
            CAST(la.applied_date AS DATETIME) as applied_on,
            ISNULL(la.action_by, '') as actioned_by,
            ISNULL(la.approval_comments, '') as comments
        FROM leave_applications_details la
        JOIN leave_types lt ON la.leave_type_id = lt.leave_type_id
        WHERE la.emp_no = ?
        ORDER BY la.applied_date DESC
        """

        cursor.execute(select_query, (emp_no,))
        rows = cursor.fetchall()

        history = []
        for row in rows:
            raw_status = row[6] or ''
            # Normalise pending/applied status labels
            if raw_status in ('Pending Manager Approval', 'Applied', 'Pending'):
                display_status = 'Pending'
            else:
                display_status = raw_status  # Approved / Rejected / Cancelled

            applied_date = row[7]
            applied_on = (
                applied_date.strftime('%Y-%m-%d')
                if applied_date and hasattr(applied_date, 'strftime')
                else str(applied_date)[:10] if applied_date else None
            )

            actioned_by = row[8] if row[8] else None
            comments = row[9] if row[9] else None

            history.append({
                'application_id': row[0],
                'leave_type':     row[1],
                'date_from':      str(row[2]) if row[2] else None,
                'date_to':        str(row[3]) if row[3] else None,
                'num_days':       float(row[4]) if row[4] is not None else 0,
                'reason':         row[5],
                'status':         display_status,
                'applied_on':     applied_on,
                'actioned_by':    actioned_by,
                'comments':       comments,
            })

        logger.info(f"Fetched {len(history)} leave history records for emp_no: {emp_no}")
        return history

    except pyodbc.Error as e:
        logger.error(f"Error fetching leave history for {emp_no}: {e}")
        return []
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


# ==================== NOTIFICATION FUNCTIONS ====================

def normalize_emp_no(emp_no):
    """
    Try to resolve the given identifier to a canonical employee number stored
    in `employee_leave_summary`.  This is useful when `emp_no` might be a
    prefix taken from an email address or any value that
    the front‑end has placed in the session.  If no matching row is found the
    original value is returned unchanged.
    """
    info = get_timesheet_employee_info(emp_no, email=None)
    return info['emp_no'] if info else emp_no


def get_employee_notifications(emp_no, limit=30):
    """
    Returns actioned (Approved/Rejected) leave applications for an employee.
    Used to drive the in-app notification bell/panel in the frontend.
    """
    # make sure we query using the canonical emp_no (numeric) so that
    # notifications are retrieved even if session stored an email prefix.
    emp_no = normalize_emp_no(emp_no)

    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # NOTE: Uses only columns confirmed to exist in Azure SQL leave_applications_details.
        # The old Supabase schema had approved_by / rejected_by / approval_date / rejection_date
        # / rejection_reason / notification_read; Azure SQL may not have all of them yet.
        # We derive actioned_by from the manager column and actioned_at from updated_date.
        # JOIN with leave_types to get the readable code/name
        select_query = """
        SELECT
            la.application_id,
            COALESCE(lt.leave_code, '') AS leave_type,
            la.date_from,
            la.date_to,
            la.status,
            COALESCE(la.action_by, '') AS actioned_by,
            TRY_CAST(COALESCE(la.updated_date, la.applied_date) AS DATETIME2) AS actioned_at,
            COALESCE(la.reason, '') AS comments,
            0 AS is_read
        FROM leave_applications_details la
        LEFT JOIN leave_types lt ON la.leave_type_id = lt.leave_type_id
        WHERE la.emp_no = ?
          AND la.status IN ('Approved', 'Rejected')
        ORDER BY CASE WHEN COALESCE(la.updated_date, la.applied_date) IS NULL THEN 1 ELSE 0 END,
                 COALESCE(la.updated_date, la.applied_date) DESC
        OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY
        """

        cursor.execute(select_query, (emp_no, limit))
        rows = cursor.fetchall()

        notifications = []
        for row in rows:
            actioned_at = row[6]
            actioned_at_str = actioned_at.isoformat() if actioned_at and hasattr(actioned_at, 'isoformat') else str(actioned_at) if actioned_at else None

            notifications.append({
                'application_id': row[0],
                'leave_type': row[1],
                'date_from': str(row[2]) if row[2] else None,
                'date_to': str(row[3]) if row[3] else None,
                'status': row[4],
                'actioned_by': row[5],
                'actioned_at': actioned_at_str,
                'comments': row[7],
                'is_read': bool(row[8]) if row[8] is not None else False
            })

        logger.info(f"Fetched {len(notifications)} notifications for emp_no: {emp_no}")
        return notifications

    except pyodbc.Error as e:
        logger.error(f"Error fetching notifications for {emp_no}: {e}")
        return []
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def mark_leave_notification_read(emp_no, application_id=None):
    """
    Marks leave notifications as read for the given employee.
    If application_id is provided, marks only that one. Otherwise marks all.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # notification_read column may not exist yet in Azure SQL — guard gracefully
        try:
            if application_id is not None:
                update_query = """
                UPDATE leave_applications_details
                SET notification_read = 1
                WHERE emp_no = ? AND application_id = ?
                """
                cursor.execute(update_query, (emp_no, application_id))
            else:
                update_query = """
                UPDATE leave_applications_details
                SET notification_read = 1
                WHERE emp_no = ? AND status IN ('Approved', 'Rejected')
                """
                cursor.execute(update_query, (emp_no,))
        except pyodbc.Error as col_err:
            # If column doesn't exist yet, log and skip — don't crash the endpoint
            logger.warning(f"notification_read column not available, skipping mark-read: {col_err}")
            return True

        conn.commit()
        logger.info(f"Marked notifications read for emp_no={emp_no}, app_id={application_id}")
        return True

    except pyodbc.Error as e:
        logger.error(f"Error marking notifications as read: {e}")
        return False
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


# ==================== TIMESHEET FUNCTIONS ====================

def get_viewable_employees(emp_no):
    """
    Returns a list of employees that the given emp_no is allowed to view timesheets for.
    If the emp_no is a top-level manager (ManagerID IS NULL), returns all employees.
    If the emp_no is a mid-level manager, returns themselves + their direct reports.
    If they are a standard employee, returns only themselves.
    Queries the Employees_hierarchy table.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Determine the user's ManagerID
        check_query = "SELECT ManagerID FROM Employees_hierarchy WHERE EmpID = ?"
        cursor.execute(check_query, (emp_no,))
        row = cursor.fetchone()
        
        if not row:
            # Employee not found in new table, fallback safely: they can only see themselves
            return [{'emp_no': emp_no, 'emp_name': 'Unknown', 'role': 'Unknown'}]
            
        manager_id = row[0]
        
        if manager_id is None or str(manager_id).strip() == '':
            # CEO / Top level: view everyone
            query = "SELECT EmpID, EmpName, Role FROM Employees_hierarchy ORDER BY EmpName"
            cursor.execute(query)
        else:
            # View self + direct reports
            query = "SELECT EmpID, EmpName, Role FROM Employees_hierarchy WHERE EmpID = ? OR ManagerID = ? ORDER BY EmpName"
            cursor.execute(query, (emp_no, emp_no))
            
        results = cursor.fetchall()
        
        employees = []
        for r in results:
            employees.append({
                'emp_no': str(r[0]),
                'emp_name': r[1],
                'role': r[2] if r[2] else 'Employee'
            })
            
        return employees
    except pyodbc.Error as e:
        logger.error(f"Error fetching viewable employees for {emp_no}: {e}")
        return [{'emp_no': emp_no, 'emp_name': 'Unknown', 'role': 'Unknown'}]
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_employee_details_viewable_team(emp_no):
    """
    Returns a list of employees for the Employee Details module.
    For Managers (including Admins operating as managers), this shows direct reports.
    Delegates to get_viewable_employees to match Manager Dashboard behavior.
    """
    return get_viewable_employees(emp_no)

def get_timesheet_employee_info(emp_no, email=None):
    """
    Returns basic employee info required by the Timesheet module.
    Reads from employee_leave_summary.

    Lookup strategy (in order):
      1. emp_no exact match (works when login found the employee in DB)
      2. emp_email exact match (fallback when emp_no is an email-prefix)
      3. email-prefix match on emp_no (last resort)

    Args:
        emp_no (str): Employee number / email prefix (from session)
        email (str): Full email address from session (optional but improves matching)

    Returns:
        dict: {emp_no, emp_name, manager} or None
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        def _run(q, params):
            cursor.execute(q, params)
            return cursor.fetchone()

        base_select = "SELECT emp_no, emp_name, manager, emp_email FROM employee_leave_summary"
        row = None

        # 1. Exact emp_no match
        row = _run(f"{base_select} WHERE emp_no = ? ORDER BY emp_no OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY", (emp_no,))

        # 2. Email match on emp_email column (handles email-prefix emp_no)
        if not row and email:
            row = _run(f"{base_select} WHERE LOWER(emp_email) = LOWER(?) ORDER BY emp_no OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY", (email,))

        # 3. Try treating emp_no as an email prefix 
        if not row and '@' not in (emp_no or ''):
            row = _run(
                f"{base_select} WHERE LOWER(emp_email) LIKE LOWER(?) ORDER BY emp_no OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY",
                (f"{emp_no}@%",)
            )

        if row:
            return {
                'emp_no': row[0],
                'emp_name': row[1],
                'manager': row[2] or '',
                'email': row[3] or '',
            }
        return None
    except pyodbc.Error as e:
        logger.error(f"[TIMESHEET] Error fetching employee info for {emp_no}: {e}")
        return None
    finally:
        if cursor: cursor.close()
        if conn: conn.close()



def get_employee_projects(emp_no):
    """
    Returns the list of active projects assigned to an employee.
    Joins employee_projects with projects table on project_code.

    Args:
        emp_no (str): Employee number (matches emp_id in employee_projects)

    Returns:
        list: [{project_id, project_code, project_name, client_name}]
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # First, try to resolve the employee ID in case emp_no is an email prefix
        resolve_query = """
        SELECT emp_no FROM employee_leave_summary
        WHERE emp_no = ? OR emp_email LIKE ?
        ORDER BY emp_no OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY
        """
        cursor.execute(resolve_query, (emp_no, f"{emp_no}@%"))
        resolved_row = cursor.fetchone()
        resolved_emp_no = resolved_row[0] if resolved_row else emp_no

        logger.info(f"[TIMESHEET] Resolving emp_no: {emp_no} -> {resolved_emp_no}")

        # Only show projects that are actively assigned to the employee AND marked active in the projects table
        query = """
        SELECT DISTINCT
            p.project_id,
            p.project_code,
            p.project_name,
            COALESCE(p.client_name, '') as client_name,
            p.is_active
        FROM projects p
        JOIN employee_projects ep ON p.project_code = ep.project_code
        WHERE ep.emp_id = ? AND ep.is_active = 1 AND p.is_active = 1
        ORDER BY project_name
        """
        cursor.execute(query, (resolved_emp_no,))
        rows = cursor.fetchall()

        logger.info(f"[TIMESHEET] Found {len(rows)} projects for emp_id: {resolved_emp_no}")

        return [
            {
                'project_id': str(row[0]) if row[0] else '',
                'project_code': row[1] or '',
                'project_name': row[2] or '',
                'client_name': row[3] or '',
                'is_active': bool(row[4]) if row[4] is not None else True,
            }
            for row in rows
        ]
    except pyodbc.Error as e:
        logger.error(f"[TIMESHEET] Error fetching projects for {emp_no}: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def get_holidays_list():
    """
    Returns all company holidays from the public.holidays table.

    Returns:
        list: [{date: 'YYYY-MM-DD', name: str, is_optional: bool}]
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        select_query = """
        SELECT holiday_date, holiday_name, is_optional
        FROM holidays
        ORDER BY holiday_date ASC
        """
        
        cursor.execute(select_query)
        rows = cursor.fetchall()

        holidays = []
        for row in rows:
            date_val = row[0]
            if hasattr(date_val, 'strftime'):
                date_val = date_val.strftime('%Y-%m-%d')
            holidays.append({
                'date': str(date_val),
                'name': row[1],
                'is_optional': bool(row[2]) if row[2] is not None else False
            })

        return holidays
    except pyodbc.Error as e:
        logger.error(f"[TIMESHEET] Error fetching holidays: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def get_monthly_timesheet(emp_no, year, month):
    """
    Gets daily aggregates of hours logged in a specific month.
    Returns a per-day summary of timesheet hours for a given month.
    Used by the calendar to show hours inside each day cell.

    Args:
        emp_no (str): Employee number
        year (int): 4-digit year
        month (int): 1-12

    Returns:
        dict: {'YYYY-MM-DD': {'total_hours': float, 'status': str, 'approval_status': str}}
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        select_query = """
        SELECT work_date, SUM(hours_spent) as total_hours, MAX(status) as status, MAX(Approval_Status) as approval_status
        FROM daily_timesheets
        WHERE emp_id = ?
          AND YEAR(work_date) = ?
          AND MONTH(work_date) = ?
        GROUP BY work_date
        """
        
        cursor.execute(select_query, (emp_no, year, month))
        rows = cursor.fetchall()

        days = {}
        for row in rows:
            date_val = row[0]
            if hasattr(date_val, 'strftime'):
                date_str = date_val.strftime('%Y-%m-%d')
            else:
                date_str = str(date_val)
                
            days[date_str] = {
                'total_hours': float(row[1]) if row[1] is not None else 0,
                'status': row[2] or 'draft',
                'approval_status': row[3] or None
            }

        return days
    except pyodbc.Error as e:
        logger.error(f"Error fetching monthly timesheet for {emp_no}: {e}")
        query = """
            SELECT
                CONVERT(varchar(10), work_date, 120) AS work_date,
                CAST(SUM(hours_spent) AS float)      AS total_hours,
                -- if any entry is 'submitted' treat the whole day as submitted
                MAX(status)                          AS status,
                MAX(Approval_Status)                 AS approval_status
            FROM daily_timesheets
            WHERE emp_id = ?
              AND YEAR(work_date) = ?
              AND MONTH(work_date) = ?
            GROUP BY work_date
            ORDER BY work_date
        """
        cursor.execute(query, (emp_no, year, month))
        rows = cursor.fetchall()
        result = {}
        for row in rows:
            result[row[0]] = {
                'total_hours': float(row[1]) if row[1] else 0.0,
                'status': row[2] or 'draft',
                'approval_status': row[3] or None
            }
        return result
    except pyodbc.Error as e:
        logger.error(f"[TIMESHEET] Error fetching monthly data for {emp_no}: {e}")
        return {}
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def get_day_timesheet(emp_no, work_date):
    """
    Returns all timesheet entries for a specific day.

    Args:
        emp_no (str): Employee number
        work_date (str): 'YYYY-MM-DD'

    Returns:
        list: [{timesheet_id, project_id, project_code, project_name,
                hours_spent, task_description, status}]
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        select_query = """
        SELECT
            CAST(dt.timesheet_id AS varchar(max)),
            CAST(dt.project_id AS varchar(max)),
            p.project_code,
            p.project_name,
            CAST(dt.hours_spent AS float),
            dt.task_description,
            dt.status,
            dt.Approval_Status,
            dt.Manager_Remarks
        FROM daily_timesheets dt
        LEFT JOIN projects p ON dt.project_id = p.project_id
        WHERE dt.emp_id = ?
          AND dt.work_date = ?
        ORDER BY dt.created_at
        """
        
        cursor.execute(select_query, (emp_no, work_date))
        rows = cursor.fetchall()
        
        return [
            {
                'timesheet_id': row[0],
                'project_id': row[1],
                'project_code': row[2] or '',
                'project_name': row[3] or '',
                'hours_spent': float(row[4]) if row[4] else 0.0,
                'task_description': row[5] or '',
                'status': row[6] or 'draft',
                'approval_status': row[7],
                'manager_remarks': row[8],
            }
            for row in rows
        ]
    except pyodbc.Error as e:
        logger.error(f"[TIMESHEET] Error fetching day data for {emp_no} on {work_date}: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def get_timesheets_by_range(emp_id, start_date, end_date):
    """
    Fetch all timesheet entries for an employee within a date range.
    Used for the manager's approval summary view.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        SELECT 
            CAST(dt.timesheet_id AS varchar(max)),
            dt.work_date,
            CAST(dt.project_id AS varchar(max)),
            p.project_name,
            CAST(dt.hours_spent AS float),
            dt.task_description,
            dt.status,
            dt.Approval_Status,
            dt.Manager_Remarks
        FROM daily_timesheets dt
        LEFT JOIN projects p ON dt.project_id = p.project_id
        WHERE dt.emp_id = ? AND dt.work_date BETWEEN ? AND ?
        ORDER BY dt.work_date DESC, dt.created_at ASC
        """
        cursor.execute(query, (emp_id, start_date, end_date))
        rows = cursor.fetchall()
        
        entries = []
        for r in rows:
            entries.append({
                'timesheet_id': r[0],
                'work_date': str(r[1]),
                'project_id': r[2],
                'project_name': r[3] or 'Unknown',
                'hours_spent': r[4],
                'task_description': r[5] or '',
                'status': r[6],
                'approval_status': r[7],
                'manager_remarks': r[8]
            })
        return entries
    except Exception as e:
        logger.error(f"[TIMESHEET] Error fetching range data for {emp_id}: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def update_timesheet_approval(emp_id, work_date, status, remarks):
    """
    Updates the Approval_Status and Manager_Remarks for all entries of a specific day.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        UPDATE daily_timesheets
        SET Approval_Status = ?, Manager_Remarks = ?
        WHERE emp_id = ? AND work_date = ?
        """
        cursor.execute(query, (status, remarks, emp_id, work_date))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"[TIMESHEET] Error updating approval for {emp_id} on {work_date}: {e}")
        return False
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def bulk_update_timesheet_approval(emp_id, start_date, end_date, status, remarks):
    """
    Bulk updates the Approval_Status and Manager_Remarks for a range of dates.
    Only updates 'submitted' entries.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        UPDATE daily_timesheets
        SET Approval_Status = ?, Manager_Remarks = ?
        WHERE emp_id = ? AND work_date BETWEEN ? AND ?
          AND status = 'submitted'
        """
        cursor.execute(query, (status, remarks, emp_id, start_date, end_date))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"[TIMESHEET] Error bulk updating approval for {emp_id} from {start_date} to {end_date}: {e}")
        return False
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def is_within_submission_window(work_date_str, holidays_list=None):

    """
    Check if a work date is within the 7-calendar-day editing window.
    A date is editable if fewer than 7 calendar days have passed from the work date.
    
    Example: Work done on Mar 1 → Editable till Mar 7 (end of day, 6 days elapsed).
             From Mar 8 (7 days elapsed) → Locked.
    
    Args:
        work_date_str (str): Work date in 'YYYY-MM-DD' format
        holidays_list (list): Optional list of holiday dates in 'YYYY-MM-DD' format
    
    Returns:
        bool: True if within editing window, False otherwise
    """
    try:
        from datetime import datetime, date, timedelta
        
        if holidays_list is None:
            # Fetch holidays from database if not provided
            holiday_rows = get_holidays_list()
            holidays_set = set(h['date'] for h in holiday_rows if not h.get('is_optional'))
        else:
            holidays_set = set(holidays_list)
        
        # Parse the work date
        work_date = datetime.strptime(work_date_str, '%Y-%m-%d').date()
        today = date.today()
        
        # Cannot edit for future dates
        if work_date > today:
            return False
        
        # Cannot edit for weekends (5=Sat, 6=Sun)
        if work_date.weekday() >= 5:
            return False
        
        # Cannot edit for holidays
        if work_date_str in holidays_set:
            return False
        
        # Calculate calendar days elapsed from work_date to today
        days_elapsed = (today - work_date).days
        
        # Allow editing if 7 or fewer calendar days have elapsed (same-day = 0, last same-weekday = 7)
        return days_elapsed <= 7
        
    except Exception as e:
        logger.error(f"[TIMESHEET] Error checking editing window for {work_date_str}: {e}")
        return False


def submit_timesheet_entries(emp_no, work_date, entries):
    """
    Submits/re-submits timesheet entries for a given day.
    Allows re-submission within the 7-calendar-day editing window.
    - First submission: Creates new entries with status='submitted'
    - Re-submission: Deletes previous entries and creates new ones

    Emp_no may be an email prefix from the session; normalize to numeric first.

    Args:
        emp_no (str): Employee number
        work_date (str): 'YYYY-MM-DD'
        entries (list): [{'project_id': str, 'hours_spent': float,
                           'task_description': str}]

    Returns:
        dict: {'success': True, 'inserted': int}

    Raises:
        ValueError: if day is outside 7-calendar-day editing window
    """
    # make sure we use canonical emp_no before any database operations
    emp_no = normalize_emp_no(emp_no)

    # Check if the work date is within the 7-calendar-day editing window
    if not is_within_submission_window(work_date):
        raise ValueError(f"Timesheet for {work_date} is beyond the 7-calendar-day editing window (locked).")

    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # Delete any existing entries (both draft and submitted) for this day to support re-submission
        # This allows employees to edit and re-submit within the 7-day window
        cursor.execute(
            "DELETE FROM daily_timesheets WHERE emp_id = ? AND work_date = ?",
            (emp_no, work_date)
        )
        logger.info(f"[TIMESHEET] Cleared previous entries for emp_no={emp_no}, work_date={work_date} to allow re-submission")

        # Pre‑fetch allowed project IDs to double-check ownership
        allowed_projects = {p['project_id'] for p in get_employee_projects(emp_no)}
        print(f"[TIMESHEET] Employee {emp_no} has access to projects: {list(allowed_projects)}")

        # SQL Server syntax: include timesheet_id and CAST for UUID, GETDATE() for current timestamp
        insert_query = """
            INSERT INTO daily_timesheets
                (timesheet_id, emp_id, project_id, work_date, hours_spent, task_description, status, created_at)
            VALUES (?, ?, CAST(? AS UNIQUEIDENTIFIER), ?, ?, ?, 'submitted', GETDATE())
        """
        inserted = 0
        logger.info(f"[TIMESHEET] Processing {len(entries)} submitted rows for emp_no={emp_no}, work_date={work_date}")
        for i, entry in enumerate(entries):
            project_id = entry.get('project_id', '').strip()
            try:
                hours = float(entry.get('hours_spent', 0))
            except (TypeError, ValueError):
                hours = 0
            desc = (entry.get('task_description', '') or '').strip()

            logger.info(f"[TIMESHEET] Entry {i+1}: project_id='{project_id}', hours={hours}, desc='{desc[:50]}...'")

            if not project_id or hours <= 0 or not desc:
                logger.warning(f"[TIMESHEET] Skipping incomplete row {i+1}: project_id={bool(project_id)}, hours={hours}, desc={bool(desc)}")
                continue

            if project_id not in allowed_projects:
                logger.error(f"[TIMESHEET] Row {i+1} uses project not assigned to {emp_no}: {project_id}")
                raise ValueError(f"Project {project_id} is not assigned to employee {emp_no}")

            logger.info(f"[TIMESHEET] Inserting row {i+1}: project_id={project_id}, hours={hours}, desc={desc[:50]}")
            try:
                import uuid
                new_id = str(uuid.uuid4())
                cursor.execute(insert_query, (new_id, emp_no, project_id, work_date, hours, desc))
                inserted += 1
                logger.info(f"[TIMESHEET] Successfully inserted entry {i+1} with ID {new_id}")
            except Exception as e:
                logger.error(f"[TIMESHEET] Failed to insert entry {i+1}: {e}")
                raise

        conn.commit()
        if inserted == 0:
            logger.warning(f"[TIMESHEET] No rows were inserted for {emp_no} on {work_date}")
        logger.info(f"[TIMESHEET] Successfully inserted {inserted} entries for {emp_no} on {work_date}")
        return {'success': True, 'inserted': inserted}

    except ValueError:
        if conn:
            conn.rollback()
        raise
    except pyodbc.Error as e:
        if conn:
            conn.rollback()
        logger.error(f"[TIMESHEET] Error submitting entries for {emp_no} on {work_date}: {e}")
        return {'success': False, 'error': str(e)}
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


# ==================== PROJECT MANAGEMENT FUNCTIONS ====================

def get_all_projects_admin():
    """
    Returns all projects for the admin project management module.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        SELECT project_id, project_code, project_name, client_name, 
               description, start_date, end_date, is_active, created_at
        FROM projects
        ORDER BY created_at DESC
        """
        cursor.execute(query)
        rows = cursor.fetchall()
        
        projects = []
        for r in rows:
            projects.append({
                'project_id': str(r[0]),
                'project_code': r[1],
                'project_name': r[2],
                'client_name': r[3] or '',
                'description': r[4] or '',
                'start_date': r[5].isoformat() if r[5] else None,
                'end_date': r[6].isoformat() if r[6] else None,
                'is_active': bool(r[7]),
                'created_at': r[8].isoformat() if r[8] else None
            })
        return projects
    except pyodbc.Error as e:
        logger.error(f"[PROJECT-MGMT] Error fetching all projects: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def add_new_project(p_code, p_name, client, desc, s_date, e_date):
    """
    Inserts a new project into the projects table.
    """
    conn = None
    cursor = None
    try:
        import uuid
        project_id = str(uuid.uuid4())
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        INSERT INTO projects (project_id, project_code, project_name, client_name, 
                             description, start_date, end_date, is_active, created_at, updated_at)
        VALUES (CAST(? AS UNIQUEIDENTIFIER), ?, ?, ?, ?, ?, ?, 1, GETDATE(), GETDATE())
        """
        cursor.execute(query, (project_id, p_code, p_name, client, desc, s_date, e_date))
        conn.commit()
        return {'success': True, 'project_id': project_id}
    except pyodbc.Error as e:
        logger.error(f"[PROJECT-MGMT] Error adding project: {e}")
        return {'success': False, 'error': str(e)}
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def update_project_admin(project_id, p_code, p_name, client, desc, s_date, e_date, is_active):
    """
    Updates an existing project in the projects table.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        UPDATE projects
        SET project_code = ?, project_name = ?, client_name = ?, description = ?, 
            start_date = ?, end_date = ?, is_active = ?, updated_at = GETDATE()
        WHERE project_id = CAST(? AS UNIQUEIDENTIFIER)
        """
        cursor.execute(query, (p_code, p_name, client, desc, s_date, e_date, 1 if is_active else 0, project_id))
        conn.commit()
        return {'success': True}
    except pyodbc.Error as e:
        logger.error(f"[PROJECT-MGMT] Error updating project {project_id}: {e}")
        return {'success': False, 'error': str(e)}
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def delete_project_admin(project_id):
    """
    Deletes a project and its associated allocations.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Get project code first (needed for allocations)
        cursor.execute("SELECT project_code FROM projects WHERE project_id = CAST(? AS UNIQUEIDENTIFIER)", (project_id,))
        row = cursor.fetchone()
        if not row:
            return {'success': False, 'error': 'Project not found'}
        p_code = row[0]

        # 1. Delete allocations first
        cursor.execute("DELETE FROM employee_projects WHERE project_code = ?", (p_code,))
        
        # 2. Delete project
        cursor.execute("DELETE FROM projects WHERE project_id = CAST(? AS UNIQUEIDENTIFIER)", (project_id,))
        
        conn.commit()
        return {'success': True}
    except pyodbc.Error as e:
        logger.error(f"[PROJECT-MGMT] Error deleting project {project_id}: {e}")
        return {'success': False, 'error': str(e)}
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_employees_for_allocation():
    """
    Returns a list of all employees (emp_no, emp_name) for the allocation dropdown.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = "SELECT emp_no, emp_name FROM employee_leave_summary ORDER BY emp_name"
        cursor.execute(query)
        rows = cursor.fetchall()
        
        return [{'emp_no': r[0], 'emp_name': r[1]} for r in rows]
    except pyodbc.Error as e:
        logger.error(f"[PROJECT-MGMT] Error fetching employees for allocation: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_project_allocations_admin(project_code):
    """
    Returns all employees assigned to a specific project with allocation details.
    For each employee, returns only the latest active row.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        SELECT ep.emp_id, els.emp_name, ep.assigned_at, ep.is_active,
               ep.allocation_start_date, ep.allocation_end_date, ep.allocation_percentage, ep.role_in_project
        FROM employee_projects ep
        JOIN employee_leave_summary els ON ep.emp_id = els.emp_no
        WHERE ep.project_code = ?
          AND ep.is_active = 1
          AND ep.assigned_at = (
              SELECT MAX(ep2.assigned_at)
              FROM employee_projects ep2
              WHERE ep2.emp_id = ep.emp_id AND ep2.project_code = ep.project_code AND ep2.is_active = 1
          )
        ORDER BY els.emp_name ASC
        """
        cursor.execute(query, (project_code,))
        rows = cursor.fetchall()
        
        allocations = []
        for r in rows:
            allocations.append({
                'emp_id': r[0],
                'emp_name': r[1],
                'assigned_at': r[2].isoformat() if r[2] else None,
                'is_active': bool(r[3]),
                'allocation_start_date': r[4].isoformat() if r[4] else None,
                'allocation_end_date': r[5].isoformat() if r[5] else None,
                'allocation_percentage': r[6] if r[6] is not None else None,
                'role_in_project': r[7] if r[7] else None
            })
        return allocations
    except pyodbc.Error as e:
        logger.error(f"[PROJECT-MGMT] Error fetching allocations for {project_code}: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def assign_employee_to_project_admin(emp_id, project_code):
    """
    Assigns an employee to a project. Always inserts a new row.
    If an active assignment already exists, returns early.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Check if already actively assigned
        check_query = "SELECT is_active FROM employee_projects WHERE emp_id = ? AND project_code = ? AND is_active = 1"
        cursor.execute(check_query, (emp_id, project_code))
        row = cursor.fetchone()
        
        if row:  # Already active
            return {'success': True, 'message': 'Already assigned'}
        
        # Always insert a new row (even if inactive rows exist)
        import uuid
        new_id = str(uuid.uuid4())
        insert_query = """
        INSERT INTO employee_projects (id, emp_id, project_code, assigned_at, is_active, updated_at)
        VALUES (CAST(? AS UNIQUEIDENTIFIER), ?, ?, GETDATE(), 1, GETDATE())
        """
        cursor.execute(insert_query, (new_id, emp_id, project_code))
            
        conn.commit()
        return {'success': True}
    except pyodbc.Error as e:
        logger.error(f"[PROJECT-MGMT] Error assigning employee {emp_id} to {project_code}: {e}")
        return {'success': False, 'error': str(e)}
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def remove_employee_from_project_admin(emp_id, project_code):
    """
    Removes (deactivates) an employee from a project.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        UPDATE employee_projects SET is_active = 0, updated_at = GETDATE()
        WHERE emp_id = ? AND project_code = ? AND is_active = 1
          AND assigned_at = (
              SELECT MAX(ep2.assigned_at) FROM employee_projects ep2
              WHERE ep2.emp_id = ? AND ep2.project_code = ? AND ep2.is_active = 1
          )
        """
        cursor.execute(query, (emp_id, project_code, emp_id, project_code))
        conn.commit()
        return {'success': True}
    except pyodbc.Error as e:
        logger.error(f"[PROJECT-MGMT] Error removing employee {emp_id} from {project_code}: {e}")
        return {'success': False, 'error': str(e)}
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def update_allocation_details_admin(emp_id, project_code, start_date, end_date, percentage, role_in_project='Data Engineer'):
    """
    Updates allocation details (start_date, end_date, percentage, role) for an employee-project assignment.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        UPDATE employee_projects 
        SET allocation_start_date = ?, allocation_end_date = ?, allocation_percentage = ?, role_in_project = ?, updated_at = GETDATE()
        WHERE emp_id = ? AND project_code = ? AND is_active = 1
          AND assigned_at = (
              SELECT MAX(ep2.assigned_at) FROM employee_projects ep2
              WHERE ep2.emp_id = ? AND ep2.project_code = ? AND ep2.is_active = 1
          )
        """
        cursor.execute(query, (start_date, end_date, percentage, role_in_project, emp_id, project_code, emp_id, project_code))
        conn.commit()
        return {'success': True}
    except pyodbc.Error as e:
        logger.error(f"[PROJECT-MGMT] Error updating allocation details for {emp_id} on {project_code}: {e}")
        return {'success': False, 'error': str(e)}
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_user_roles_admin(emp_no):
    """
    Returns a list of role names for the given employee.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        SELECT r.Role_Name 
        FROM Employee_Role_Map erm
        JOIN Roles r ON erm.Role_ID = r.Role_id
        WHERE erm.EmpID = ?
        """
        cursor.execute(query, (emp_no,))
        rows = cursor.fetchall()
        return [row[0] for row in rows]
    except pyodbc.Error as e:
        logger.error(f"[PROJECT-MGMT] Error fetching roles for {emp_no}: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


# ==================== APPLY LEAVE (NEW SCHEMA) FUNCTIONS ====================

def get_leave_types_list(emp_no=None):
    """
    Fetches all active leave types from the leave_types table.
    If emp_no is provided, it attempts to match the leave_policy specific to the employee's gender.

    Returns:
        list[dict]: Each dict has leave_type_id, leave_type_code, leave_type_name, description
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        gender_filter = "All"
        if emp_no:
            cursor.execute("SELECT emp_gender FROM employee_leave_summary WHERE EMP_NO = ?", (emp_no,))
            gender_row = cursor.fetchone()
            if gender_row and gender_row[0]:
                gender_filter = gender_row[0]
                
        cursor.execute("""
            SELECT 
                lt.leave_type_id, 
                lt.leave_code, 
                lt.leave_name, 
                lt.description,
                lp.allow_half_day,
                lp.max_days_per_request,
                lp.max_continuous_days,
                lp.min_advance_notice_days,
                lp.medical_proof_required
            FROM leave_types lt
            LEFT JOIN leave_policy lp ON lt.leave_type_id = lp.leave_type_id AND lp.is_active = 1
            WHERE lt.is_active = 1
              AND (lp.gender_applicable IS NULL OR lp.gender_applicable = 'All' OR lp.gender_applicable = ?)
            ORDER BY lt.leave_name
        """, (gender_filter,))
        rows = cursor.fetchall()
        
        # Note: If gender specific rules apply, the UI still gets a baseline, 
        # and backend enforces strictly. For better UX, we could pass gender.
        
        return [
            {
                'leave_type_id': r[0],
                'leave_type_code': r[1],
                'leave_type_name': r[2],
                'description': r[3] or '',
                'allow_half_day': bool(r[4]),
                'allow_session': bool(r[4]), # Infer session from half_day
                'max_days_per_request': int(r[5]) if r[5] is not None else None,
                'max_continuous_days': int(r[6]) if r[6] is not None else None,
                'min_advance_notice_days': int(r[7]) if r[7] is not None else 0,
                'medical_proof_required': bool(r[8])
            }
            for r in rows
        ]
    except Exception as e:
        logger.error(f"[APPLY-LEAVE] Error fetching leave types: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def get_manager_info_for_employee(emp_no):
    """
    Returns the manager name and email for the given emp_no.
    Reads manager name and ManagerID from Employees_hierarchy,
    then resolves the email via employee_leave_summary.

    Returns:
        dict | None: {'manager_name': str, 'manager_email': str}
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # Step 1: Get manager name and ManagerID from hierarchy
        cursor.execute("""
            SELECT ManagerName, ManagerID
            FROM Employees_hierarchy
            WHERE EmpID = ?
        """, (emp_no,))
        row = cursor.fetchone()
        if not row:
            logger.warning(f"[APPLY-LEAVE] No manager found for emp_no={emp_no}")
            return None

        manager_name = row[0]
        manager_id   = row[1]

        # Step 2: Resolve manager email — try by ManagerID first, then by name
        manager_email = None
        if manager_id:
            cursor.execute("""
                SELECT emp_email
                FROM employee_leave_summary
                WHERE emp_no = ?
            """, (str(manager_id),))
            r = cursor.fetchone()
            if r:
                manager_email = r[0]

        if not manager_email and manager_name:
            cursor.execute("""
                SELECT TOP 1 emp_email
                FROM employee_leave_summary
                WHERE emp_name = ?
            """, (manager_name,))
            r = cursor.fetchone()
            if r:
                manager_email = r[0]

        return {'manager_name': manager_name or '', 'manager_email': manager_email or ''}

    except Exception as e:
        logger.error(f"[APPLY-LEAVE] Error fetching manager info for {emp_no}: {e}")
        return None
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def submit_leave_application_v2(emp_no, leave_type_id, date_from, date_to,
                                 no_of_days, half_day_flag, session_flag, reason, document_url=None):
    """
    Inserts a leave application using the new leave_applications_details schema.

    Args:
        emp_no (str): Employee number
        leave_type_id (int): FK to leave_types.leave_type_id
        date_from (str): 'YYYY-MM-DD'
        date_to (str): 'YYYY-MM-DD'
        no_of_days (float): Number of days (0.5 for half-day)
        half_day_flag (bool): True if half-day leave
        session_flag (str | None): 'FH', 'SH', or None for full day
        reason (str): Reason for leave
        document_url (str | None): URL of supporting document in blob storage

    Returns:
        int | None: application_id on success, None on failure
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # Compute financial year from date_from
        from_dt = datetime.strptime(date_from, '%Y-%m-%d')
        year  = from_dt.year
        month = from_dt.month
        if month >= 4:
            financial_year = f"{year}-{str(year + 1)[2:]}"
        else:
            financial_year = f"{year - 1}-{str(year)[2:]}"

        insert_query = """
        INSERT INTO leave_applications_details
            (emp_no, leave_type_id, financial_year, date_from, date_to,
             no_of_days, half_day_flag, session, reason, attachment_url, status,
             applied_date, created_date)
        OUTPUT INSERTED.application_id
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending',
                SYSDATETIMEOFFSET(), SYSDATETIMEOFFSET())
        """

        cursor.execute(insert_query, (
            emp_no, int(leave_type_id), financial_year, date_from, date_to,
            float(no_of_days), 1 if half_day_flag else 0,
            session_flag if session_flag else None,
            reason, document_url
        ))

        row    = cursor.fetchone()
        app_id = row[0] if row else None
        conn.commit()

        if app_id:
            logger.info(f"[APPLY-LEAVE] Application id={app_id} created for emp_no={emp_no}")
        return app_id

    except Exception as e:
        logger.error(f"[APPLY-LEAVE] Error submitting leave application v2: {e}")
        if conn:
            try: conn.rollback()
            except: pass
        return None
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
