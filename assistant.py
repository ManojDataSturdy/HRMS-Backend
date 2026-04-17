from crewai import Agent, Task, Crew, Process, LLM
import requests
from crewai.tools import tool
from docx import Document
import pandas as pd
import os
import matplotlib.pyplot as plt
import io, traceback, contextlib, glob, time, shutil, subprocess, json, tempfile
from langchain_community.vectorstores import FAISS
from openai import AzureOpenAI
from dotenv import load_dotenv
load_dotenv()
from sqlalchemy import create_engine, text
import urllib.parse
import re
from datetime import datetime, timedelta
from typing import Dict, List, Tuple
from db_connection import submit_leave_application, send_leave_application_email, get_connection, get_holidays


os.environ['OTEL_SDK_DISABLED'] = 'true'

# Global process flow tracking
process_flow = []

def add_process_step(agent, action):
    """Add a step to the process flow"""
    process_flow.append({
        'agent': agent,
        'action': action
    })

def get_process_flow():
    """Return and clear the process flow"""
    global process_flow
    flow = process_flow.copy()
    process_flow = []
    return flow
# document_path="Employee Handbook-DataSturdy Consulting.docx"

# search_service_endpoint = "https://icicipoc.search.windows.net"
# Azure OpenAI Configuration
AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT", "").strip()
AZURE_OPENAI_API_KEY = os.getenv("AZURE_OPENAI_API_KEY", "").strip()
AZURE_OPENAI_API_VERSION = os.getenv("AZURE_OPENAI_API_VERSION", "2025-01-01-preview").strip()
AZURE_OPENAI_DEPLOYMENT = os.getenv("AZURE_OPENAI_DEPLOYMENT", "gpt-4o").strip()

# Database connection details for Leave Tracking - loaded from environment
SERVER = os.getenv('DB_SERVER')
DB_USERNAME = os.getenv('DB_USERNAME')
DB_PASSWORD = os.getenv('DB_PASSWORD')
DATABASE = os.getenv('DB_NAME')

# Leave Type Configuration - Fetched from database dynamically
# Keeping minimal fallback for backward compatibility
LEAVE_TYPES = {}  # Will be populated from leave_types table
ANNUAL_LEAVE_ALLOCATION = {}  # Will be populated from leave_policy table

# Leave Policies with Details
LEAVE_POLICIES = {
    'ML': {
        'name': 'Maternity Leave',
        'description': 'Available for mothers to be away from work both before and after having a baby to raise the child.',
        'duration_first_two': '182 days (26 weeks)',
        'duration_subsequent': '84 days (12 weeks)',
        'eligibility': 'Employees are eligible for maternity leave for first two babies at 182 days, and subsequent births at 84 days.'
    },
    'PL_PAT': {
        'name': 'Paternity Leave',
        'description': 'Available for fathers to be away from work to spend time with their newborn baby.',
        'duration': '15 days',
        'eligibility': 'Employees can avail of paternity leave after the birth of the child.'
    }
}

def _load_holidays():
    """
    Loads company and optional holidays live from the Supabase holidays table.
    Returns two dicts keyed by 'YYYY-MM-DD': {'name': str, 'day': str}.
    Falls back to empty dicts if the DB is unavailable.
    """
    try:
        company, optional = get_holidays()
        return company, optional
    except Exception as e:
        print(f"[HOLIDAY] Warning: could not load holidays from DB: {e}")
        return {}, {}

# get_db_connection() has been removed - using get_connection() from db_connection.py instead

def get_employee_leave_form_data(emp_no: str) -> Dict:
    """
    Retrieves structured leave form data for pre-filling form fields.
    Returns employee details, leave balance, and other necessary information.
    Filters leave types based on employee gender.
    
    Args:
        emp_no (str): Employee number
    
    Returns:
        dict: Structured data for form pre-filling
    """
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        add_process_step("Leave Form Data", f"Fetching form data for employee {emp_no}")
        
        # 1. Get employee data (including gender) from employee_leave_summary
        cursor.execute("""
            SELECT emp_no, emp_name, manager, COALESCE(emp_gender, 'Both') as gender
            FROM employee_leave_summary 
            WHERE CAST(emp_no AS NVARCHAR) = ?
        """, (emp_no,))
        emp_row = cursor.fetchone()
        
        if not emp_row:
            add_process_step("Leave Form Data", f"Employee {emp_no} not found")
            return {
                'success': False,
                'error': f'Employee {emp_no} not found in database'
            }
        
        emp_name = emp_row[1]
        manager = emp_row[2]
        gender = emp_row[3]

        # 2. Fetch leave types and policies with gender filtering
        # Join with leave_policy to get gender_applicable rule
        # Join with employee_leave_balance to get real-time balance
        query = """
        SELECT 
            lt.leave_code, 
            lt.leave_name,
            ISNULL(elb.allocated_leaves, 0) + ISNULL(elb.carry_forward_leaves, 0) as total_allocated,
            ISNULL(elb.used_leaves, 0) as used,
            lp.allow_half_day, 
            lp.gender_applicable,
            lt.leave_type_id,
            lp.max_days_per_request,
            lp.max_continuous_days,
            lp.min_advance_notice_days,
            lp.medical_proof_required
        FROM leave_types lt
        JOIN leave_policy lp ON lt.leave_type_id = lp.leave_type_id AND lp.is_active = 1
        LEFT JOIN employee_leave_balance elb 
            ON elb.leave_type_id = lt.leave_type_id AND elb.emp_no = ?
        WHERE lt.is_active = 1
        AND (lp.gender_applicable IS NULL OR lp.gender_applicable = 'All' OR lp.gender_applicable = ?)
        ORDER BY lt.leave_name
        """
        
        cursor.execute(query, (emp_no, gender))
        rows = cursor.fetchall()
        
        leave_types = []
        leave_balance = {}
        consumed = {}
        annual_allocation = {}
        
        for row in rows:
            code = row[0]
            name = row[1]
            allocated = float(row[2])
            used = float(row[3])
            allow_half = bool(row[4])
            lt_id = row[6]
            max_days = int(row[7]) if row[7] is not None else None
            max_cont = int(row[8]) if row[8] is not None else None
            min_notice = int(row[9]) if row[9] is not None else 0
            proof_req = bool(row[10])
            
            # Map code for return dicts
            # Frontend uses 'PL' but DB might use 'PL_PAT'
            display_code = 'PL' if code == 'PL_PAT' else code
            
            leave_types.append({
                'leave_type_id': lt_id,
                'code': display_code,
                'name': name,
                'available': allocated - used,
                'allocated': allocated,
                'allow_half_day': allow_half,
                'max_days_per_request': max_days,
                'max_continuous_days': max_cont,
                'min_advance_notice_days': min_notice,
                'medical_proof_required': proof_req
            })
            
            leave_balance[display_code] = allocated - used
            consumed[display_code] = used
            annual_allocation[display_code] = allocated
            
        add_process_step("Leave Form Data", f"Successfully retrieved filtered form data for {emp_name}")
        
        return {
            'success': True,
            'emp_no': emp_no,
            'emp_name': emp_name,
            'manager': manager,
            'gender': gender,
            'leave_balance': leave_balance,
            'consumed': consumed,
            'leave_types': leave_types,
            'annual_allocation': annual_allocation
        }
        
    except Exception as e:
        print(f"Error getting leave form data for {emp_no}: {e}")
        import traceback
        traceback.print_exc()
        return {
            'success': False,
            'error': str(e)
        }
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()

def convert_date_format(date_str: str) -> str:
    """
    Convert date from formats like '28th Jan 2026', '28th January 2026', or 'YYYY-MM-DD' to 'YYYY-MM-DD'
    
    Args:
        date_str (str): Date string in format '28th Jan 2026' or 'YYYY-MM-DD'
    
    Returns:
        str: Date in 'YYYY-MM-DD' format
    """
    try:
        # If already in YYYY-MM-DD format, return as is
        if len(date_str) == 10 and date_str[4] == '-' and date_str[7] == '-':
            return date_str
        
        # Try parsing formats like "28th Jan 2026" or "28th January 2026"
        date_str_clean = date_str.strip()
        
        # Remove ordinal suffix (st, nd, rd, th)
        date_str_clean = re.sub(r'(\d+)(st|nd|rd|th)\s+', r'\1 ', date_str_clean)
        
        # Try parsing with full month name first
        try:
            parsed_date = datetime.strptime(date_str_clean, '%d %B %Y')
            return parsed_date.strftime('%Y-%m-%d')
        except ValueError:
            pass
        
        # Try parsing with abbreviated month name
        try:
            parsed_date = datetime.strptime(date_str_clean, '%d %b %Y')
            return parsed_date.strftime('%Y-%m-%d')
        except ValueError:
            pass
        
        # If nothing works, raise error
        raise ValueError(f"Unable to parse date: {date_str}")
    
    except Exception as e:
        raise ValueError(f"Date conversion error for '{date_str}': {str(e)}")


@tool('resolve_relative_date')
def resolve_relative_date(relative_date_text: str) -> str:
    """
    Converts relative date expressions like 'tomorrow', 'next Monday', 'day after tomorrow', etc.
    to absolute dates in YYYY-MM-DD format using current date as reference.
    
    This is a CRITICAL tool for the Leave Agent to understand human-readable date expressions
    when users say "apply leave tomorrow" or "next week".
    
    Args:
        relative_date_text (str): Human-readable date expression like:
            - 'tomorrow'
            - 'today'
            - 'day after tomorrow'
            - 'next Monday'
            - 'next week'
            - 'this Friday'
            - '2 days from now'
            - 'next month'
            
    Returns:
        str: Absolute date in YYYY-MM-DD format (e.g., '2026-01-30')
    
    Examples:
        - 'tomorrow' -> '2026-01-30' (if today is 2026-01-29)
        - 'next Monday' -> '2026-02-02' (if today is 2026-01-29 which is Wednesday)
        - 'day after tomorrow' -> '2026-01-31'
    """
    from datetime import datetime, timedelta
    import re
    
    add_process_step("Leave Agent", f"Resolving relative date: '{relative_date_text}'")
    
    try:
        relative_text = relative_date_text.lower().strip()
        today = datetime.now().date()
        
        # Handle 'today'
        if relative_text in ['today', 'current date']:
            result = today.strftime('%Y-%m-%d')
            add_process_step("Leave Agent", f"Resolved 'today' to {result}")
            return result
        
        # Handle 'tomorrow'
        if relative_text == 'tomorrow':
            result = (today + timedelta(days=1)).strftime('%Y-%m-%d')
            add_process_step("Leave Agent", f"Resolved 'tomorrow' to {result}")
            return result
        
        # Handle 'day after tomorrow' or 'next day'
        if relative_text in ['day after tomorrow', 'day after today']:
            result = (today + timedelta(days=2)).strftime('%Y-%m-%d')
            add_process_step("Leave Agent", f"Resolved 'day after tomorrow' to {result}")
            return result
        
        # Handle day-specific dates like 'next Monday', 'this Friday', etc.
        day_names = {
            'monday': 0, 'tuesday': 1, 'wednesday': 2, 'thursday': 3,
            'friday': 4, 'saturday': 5, 'sunday': 6
        }
        
        for day_name, day_num in day_names.items():
            # Handle 'next Monday', 'next Tuesday', etc.
            if f'next {day_name}' in relative_text:
                days_ahead = day_num - today.weekday()
                if days_ahead <= 0:  # Target day already happened this week
                    days_ahead += 7
                result = (today + timedelta(days=days_ahead)).strftime('%Y-%m-%d')
                add_process_step("Leave Agent", f"Resolved 'next {day_name}' to {result}")
                return result
            
            # Handle 'this Monday', 'this Friday', etc.
            if f'this {day_name}' in relative_text:
                days_ahead = day_num - today.weekday()
                if days_ahead < 0:  # Target day already happened this week
                    days_ahead += 7
                elif days_ahead == 0:  # Today is the target day
                    days_ahead = 0
                result = (today + timedelta(days=days_ahead)).strftime('%Y-%m-%d')
                add_process_step("Leave Agent", f"Resolved 'this {day_name}' to {result}")
                return result
        
        # Handle relative days like '2 days from now', 'in 3 days', etc.
        days_match = re.search(r'(\d+)\s*days?\s*(?:from now|from today|later|in the future)', relative_text)
        if days_match:
            num_days = int(days_match.group(1))
            result = (today + timedelta(days=num_days)).strftime('%Y-%m-%d')
            add_process_step("Leave Agent", f"Resolved '{num_days} days from now' to {result}")
            return result
        
        # Handle 'in N days'
        in_match = re.search(r'in\s+(\d+)\s*days?', relative_text)
        if in_match:
            num_days = int(in_match.group(1))
            result = (today + timedelta(days=num_days)).strftime('%Y-%m-%d')
            add_process_step("Leave Agent", f"Resolved 'in {num_days} days' to {result}")
            return result
        
        # Handle 'next week' (Monday of next week)
        if 'next week' in relative_text:
            days_ahead = 0 - today.weekday()  # Monday is 0
            if days_ahead >= 0:  # If today is Monday-Sunday
                days_ahead += 7
            result = (today + timedelta(days=days_ahead)).strftime('%Y-%m-%d')
            add_process_step("Leave Agent", f"Resolved 'next week' to {result}")
            return result
        
        # Handle 'this week' (Monday of this week)
        if 'this week' in relative_text:
            days_ahead = 0 - today.weekday()  # Monday is 0
            result = (today + timedelta(days=days_ahead)).strftime('%Y-%m-%d')
            add_process_step("Leave Agent", f"Resolved 'this week' to {result}")
            return result
        
        # Handle 'weekend' (Saturday of current/next week)
        if 'weekend' in relative_text or 'saturday' in relative_text:
            days_ahead = 5 - today.weekday()  # Saturday is 5
            if days_ahead < 0:  # If Saturday already happened
                days_ahead += 7
            result = (today + timedelta(days=days_ahead)).strftime('%Y-%m-%d')
            add_process_step("Leave Agent", f"Resolved 'weekend' to {result}")
            return result
        
        # If we couldn't resolve it, return error message
        error_msg = (f"Could not resolve relative date: '{relative_date_text}'. "
                    f"Please use formats like: 'tomorrow', 'next Monday', 'in 3 days', "
                    f"'this Friday', 'day after tomorrow', or provide exact date in format 'DD Mon YYYY'")
        add_process_step("Leave Agent", f"ERROR: {error_msg}")
        return error_msg
        
    except Exception as e:
        error_msg = f"Error resolving relative date '{relative_date_text}': {str(e)}"
        add_process_step("Leave Agent", f"ERROR: {error_msg}")
        return error_msg


AZURE_EMBEDDING_DEPLOYMENT = os.getenv("AZURE_EMBEDDING_DEPLOYMENT", "text-embedding-3-small")
# Use specific version for embeddings if available, else default
AZURE_EMBEDDING_API_VERSION = os.getenv("api_version_embedding", os.getenv("AZURE_OPENAI_API_VERSION"))

def embedings_creation(text, model=None):
    # Use default model from env if not specified
    if model is None:
        model = AZURE_EMBEDDING_DEPLOYMENT
        
    try:
        client = AzureOpenAI(
            api_key=AZURE_OPENAI_API_KEY,
            api_version=AZURE_EMBEDDING_API_VERSION,
            azure_endpoint=AZURE_OPENAI_ENDPOINT
        )
        response = client.embeddings.create(input=[text], model=model)
        return response.data[0].embedding
    except Exception as e:
        print(f"Error generating embedding: {e}")
        return None

@tool('document_search_tool')
def get_datasturdy_policies_info(query: str) -> str:
    '''
    Search DataSturdy policy documents.

    NOTE: the original implementation relied on PostgreSQL's pgvector
    extension for vector similarity search. Azure SQL Database does not
    support pgvector or the ::vector syntax. This tool is therefore **not
    compatible with the current SQL Server backend**. You may either
    migrate the vector index to an external service (e.g., Azure Cognitive
    Search, Pinecone) or keep a separate PostgreSQL instance for policy
    search.
    '''
    add_process_step("Policy Agent", "Document search is disabled on SQL Server")
    return "Error: document search tool requires a compatible vector index (pgvector) which is unavailable on SQL Server."

    # COMMENTED OUT: Old Azure Search implementation
    # top_k = 3
    # all_chunks = []

    # # Initialize search client
    # add_process_step("Policy Agent", "Connecting to Azure Search Service")
    # search_client = SearchClient(
    #     endpoint=search_service_endpoint,
    #     index_name=index_name,
    #     credential=AzureKeyCredential(search_api_key)
    # )

    # add_process_step("Policy Agent", "Generating embeddings for query")
    # # Generate embedding for this query
    # query_embedding = embedings_creation(query)

    # # Vectorized search
    # add_process_step("Policy Agent", "Performing vector similarity search")
    # vector_query = VectorizedQuery(
    #     vector=query_embedding,
    #     k_nearest_neighbors=top_k,
    #     fields="embedding"
    # )
    # results = search_client.search(
    #     search_text="",   # empty because we're using vector search
    #     vector_queries=[vector_query],
    #     select=["content"]
    # )

    # add_process_step("Policy Agent", f"Retrieved {top_k} relevant documents")
    # # Collect top chunks for this query
    # top_chunks = [result["content"] for result in results]
    # all_chunks.extend(top_chunks)

    # add_process_step("Policy Agent", "Processing and combining search results")
    # combined_text = " ".join(all_chunks)
    # return combined_text if combined_text else "No relevant data found."

@tool
def get_employee_certificate_info(query: str) -> str:
    '''
    This tool retrieves and analyzes employee certification information from the employee database.
    It returns the complete dataset for the agent to analyze and answer any type of certification query.
    
    Args:
        query (str): Any query about certifications - the tool provides full data for analysis
    
    Returns:
        str: Complete employee certification database with statistics
    '''
    try:
        add_process_step("Certificate Agent", "Loading employee certification database")
        # Load the Excel file
        df = pd.read_excel('Certification.xlsx')
        add_process_step("Certificate Agent", f"Loaded {len(df)} employee records")
        
        # Standardize certification count column
        add_process_step("Certificate Agent", "Standardizing certification data")
        cert_count_col = None
        for col in ['No of Certifications', 'No of Certification', 'Total Certifications']:
            if col in df.columns:
                cert_count_col = col
                df[cert_count_col] = pd.to_numeric(df[cert_count_col], errors='coerce').fillna(0)
                break
        
        add_process_step("Certificate Agent", "Building comprehensive database response")
        # Build complete database response
        result = "EMPLOYEE CERTIFICATION DATABASE\n"
        result += "=" * 50 + "\n\n"
        
        for idx, row in df.iterrows():
            result += f"{row['Names']}\n"
            
            if pd.notna(row.get('Employment type')):
                result += f"Employment Type: {row['Employment type']}\n"
            
            if pd.notna(row.get('Certifications')):
                certs = row['Certifications']
                result += f"Certifications:\n"
                if isinstance(certs, str):
                    cert_list = [c.strip() for c in certs.split('\n') if c.strip()]
                    for i, cert in enumerate(cert_list, 1):
                        result += f"  {i}. {cert}\n"
                else:
                    result += f"  {certs}\n"
            
            if pd.notna(row.get('Most Recent Certificate')):
                result += f"Most Recent Certification: {row['Most Recent Certificate']}\n"
            
            if pd.notna(row.get('Date')):
                result += f"Certification Date: {row['Date']}\n"
            
            if cert_count_col and pd.notna(row[cert_count_col]):
                result += f"Total Certifications: {int(row[cert_count_col])}\n"
            
            result += "\n"
        
        # Add summary statistics
        add_process_step("Certificate Agent", "Calculating summary statistics")
        result += "SUMMARY STATISTICS\n"
        result += "=" * 50 + "\n"
        result += f"Total Employees: {len(df)}\n"
        
        if cert_count_col:
            result += f"Average Certifications: {df[cert_count_col].mean():.2f}\n"
            result += f"Maximum Certifications: {int(df[cert_count_col].max())}\n"
            result += f"Minimum Certifications: {int(df[cert_count_col].min())}\n"
            result += f"Total Certifications Overall: {int(df[cert_count_col].sum())}\n"
        
        add_process_step("Certificate Agent", f"Analyzing query: {query[:50]}...")
        result += "\nQUERY ANALYSIS\n"
        result += "=" * 50 + "\n"
        result += f"Query: {query}\n\n"
        result += "Analyzing the above employee certification data to answer your specific question.\n"
        
        add_process_step("Certificate Agent", "Query analysis complete")
        return result
        
    except FileNotFoundError:
        add_process_step("Certificate Agent", "ERROR: Certification file not found")
        return "Error: Employee certification file 'Certification.xlsx' not found. Please ensure the file exists in the current directory."
    except KeyError as e:
        add_process_step("Certificate Agent", f"ERROR: Column not found - {str(e)}")
        return f"Error: Column not found in Excel file: {str(e)}. Please check the Excel file structure."
    except Exception as e:
        add_process_step("Certificate Agent", f"ERROR: {str(e)}")
        return f"Error reading certification data: {str(e)}"


# ==================== LEAVE TRACKING TOOLS ====================

@tool('get_holidays_list')
def get_holidays_list(holiday_type: str = 'all') -> str:
    """
    Retrieves the list of company holidays and/or optional holidays from the database.
    Always call this tool when the user asks to list, show, or view holidays.

    Args:
        holiday_type (str): Which holidays to fetch:
            - 'all'      → both company + optional holidays (default)
            - 'company'  → mandatory company holidays only
            - 'optional' → optional holidays only (employees choose 2)

    Returns:
        str: Formatted table of holidays with date, name, day, and type
    """
    add_process_step("Leave Agent", f"Fetching holidays from database (type={holiday_type})")

    try:
        company_holidays, optional_holidays = get_holidays()

        result = ""

        if holiday_type in ('all', 'company') and company_holidays:
            result += "COMPANY HOLIDAYS (Mandatory)\n"
            result += "=" * 60 + "\n"
            result += f"{'Date':<14} {'Day':<12} {'Holiday Name'}\n"
            result += "-" * 60 + "\n"
            for date_str, info in sorted(company_holidays.items()):
                result += f"{date_str:<14} {info.get('day',''):<12} {info['name']}\n"
            result += f"\nTotal: {len(company_holidays)} company holidays\n"

        if holiday_type in ('all', 'optional') and optional_holidays:
            if result:
                result += "\n"
            result += "OPTIONAL HOLIDAYS (Choose any 2)\n"
            result += "=" * 60 + "\n"
            result += f"{'Date':<14} {'Day':<12} {'Holiday Name'}\n"
            result += "-" * 60 + "\n"
            for date_str, info in sorted(optional_holidays.items()):
                result += f"{date_str:<14} {info.get('day',''):<12} {info['name']}\n"
            result += f"\nTotal: {len(optional_holidays)} optional holidays (You may avail any 2)\n"

        if not result:
            result = f"No holidays found for type '{holiday_type}'. Please check the database."

        add_process_step("Leave Agent", f"Holiday list retrieved: {len(company_holidays)} company, {len(optional_holidays)} optional")
        return result

    except Exception as e:
        add_process_step("Leave Agent", f"ERROR fetching holidays: {str(e)}")
        return f"Error retrieving holiday list: {str(e)}"


@tool('get_employee_leave_balance')
def get_employee_leave_balance(emp_no: str) -> str:
    """
    Retrieves the current leave balance for an employee.
    
    Args:
        emp_no (str): Employee number
    
    Returns:
        str: Formatted leave balance information
    """
    add_process_step("Leave Agent", f"Querying leave balance for employee: {emp_no}")
    
    try:
        from db_connection import get_employee_leave_summary as get_leave_summary
        
        summary = get_leave_summary(emp_no)
        if not summary:
            add_process_step("Leave Agent", f"Employee {emp_no} not found")
            return f"Employee {emp_no} not found in the system."
        
        emp_name = summary['emp_name']
        manager = summary['manager']
        
        add_process_step("Leave Agent", f"Retrieved data for {emp_name}")
        
        result = f"EMPLOYEE LEAVE BALANCE\n"
        result += "=" * 60 + "\n\n"
        result += f"Employee ID: {emp_no}\n"
        result += f"Employee Name: {emp_name}\n"
        result += f"Manager: {manager}\n\n"
        result += "LEAVE BALANCE SUMMARY\n"
        result += "-" * 60 + "\n"
        
        leave_names = summary.get('leave_names', {})
        for code, alloc in summary.get('allocated', {}).items():
            cons = summary['consumed'].get(code, 0)
            rem = summary['remaining'].get(code, 0)
            name = leave_names.get(code, code)
            result += f"{name} ({code})".ljust(30) + f" Allocated: {alloc:<3} Consumed: {cons:<3} Remaining: {rem:<3}\n"
        
        add_process_step("Leave Agent", "Leave balance retrieved successfully")
        return result
        
    except Exception as e:
        add_process_step("Leave Agent", f"ERROR: {str(e)}")
        return f"Error retrieving leave balance: {str(e)}"

@tool('get_employee_leave_transactions')
def get_employee_leave_transactions(emp_no: str, status: str = None) -> str:
    """
    Retrieves leave transaction history for an employee.
    
    Args:
        emp_no (str): Employee number
        status (str): Optional filter by status. Exact DB values are:
                      'Pending Manager Approval' - submitted, awaiting manager action
                      'Approved'                 - approved by manager
                      'Rejected'                 - rejected by manager
                      'Cancelled'                - cancelled by employee
                      When user asks for 'pending' or 'pending approvals', use 'Pending Manager Approval'.
    
    Returns:
        str: Formatted leave transaction history
    """
    # Normalize common status aliases to actual DB values
    STATUS_ALIAS_MAP = {
        'applied': 'Pending Manager Approval',
        'pending': 'Pending Manager Approval',
        'pending approval': 'Pending Manager Approval',
        'waiting': 'Pending Manager Approval',
        'waiting for approval': 'Pending Manager Approval',
        'approved': 'Approved',
        'rejected': 'Rejected',
        'declined': 'Rejected',
        'cancelled': 'Cancelled',
        'canceled': 'Cancelled',
    }
    if status:
        status = STATUS_ALIAS_MAP.get(status.lower().strip(), status)
    
    add_process_step("Leave Agent", f"Fetching leave transactions for employee: {emp_no}")
    print(f"DEBUG: get_employee_leave_transactions called with emp_no='{emp_no}', status='{status}'")
    
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        if status:
            query = """
            SELECT 
                emp_no,
                employee_name,
                leave_type,
                date_from,
                date_to,
                no_of_days,
                status,
                reason,
                applied_date
            FROM leave_applications_details
            WHERE emp_no = ? AND status = ?
            ORDER BY applied_date DESC
            """
            cursor.execute(query, (emp_no, status))
            add_process_step("Leave Agent", f"Filtered by status: {status}")
        else:
            query = """
            SELECT 
                emp_no,
                employee_name,
                leave_type,
                date_from,
                date_to,
                no_of_days,
                status,
                reason,
                applied_date
            FROM leave_applications_details
            WHERE emp_no = ?
            ORDER BY applied_date DESC
            """
            cursor.execute(query, (emp_no,))
        
        rows = cursor.fetchall()
        conn.close()
        
        if not rows:
            add_process_step("Leave Agent", "No leave transactions found")
            return f"No leave transactions found for employee {emp_no}."
        
        add_process_step("Leave Agent", f"Found {len(rows)} transactions")
        
        result = f"LEAVE TRANSACTION HISTORY\n"
        result += "=" * 80 + "\n\n"
        result += f"Employee: {rows[0][1]} (ID: {emp_no})\n\n"
        
        for emp_no_col, emp_name, leave_type, date_from, date_to, no_of_days, status, reason, applied_date in rows:
            # Fetch leave type name from database
            cursor.execute("SELECT leave_name FROM leave_types WHERE leave_code = ?", (leave_type,))
            lt_row = cursor.fetchone()
            leave_type_name = f"{lt_row[0]} ({leave_type})" if lt_row else leave_type
            
            result += f"Leave Type: {leave_type_name}\n"
            result += f"Period: {date_from} to {date_to}\n"
            result += f"Days: {no_of_days}\n"
            result += f"Status: {status}\n"
            result += f"Reason: {reason}\n"
            result += f"Applied Date: {applied_date}\n"
            result += "-" * 80 + "\n"
        
        add_process_step("Leave Agent", "Transactions formatted successfully")
        return result
        
    except Exception as e:
        add_process_step("Leave Agent", f"ERROR: {str(e)}")
        return f"Error retrieving leave transactions: {str(e)}"

@tool('get_team_leave_status')
def get_team_leave_status(manager_name: str) -> str:
    """
    Retrieves leave status for all employees under a manager.
    
    Args:
        manager_name (str): Manager's name
    
    Returns:
        str: Formatted team leave status
    """
    add_process_step("Leave Agent", f"Querying team leave status for manager: {manager_name}")
    
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        SELECT 
            s.Emp_No,
            s.Emp_Name,
            s.Consumed_CL,
            s.Consumed_SL,
            s.Consumed_EL,
            s.Consumed_OH,
            s.Consumed_PL,
            s.Consumed_ML
        FROM Employee_Leave_Summary s
        WHERE s.Manager = ?
        ORDER BY s.Emp_Name
        """
        
        cursor.execute(query, (manager_name,))
        rows = cursor.fetchall()
        conn.close()
        
        if not rows:
            add_process_step("Leave Agent", f"No employees found for manager: {manager_name}")
            return f"No employees found under manager {manager_name}."
        
        add_process_step("Leave Agent", f"Retrieved {len(rows)} team members")
        
        result = f"TEAM LEAVE STATUS - {manager_name}\n"
        result += "=" * 100 + "\n\n"
        
        for emp_no, emp_name, cl, sl, el, oh, pl, ml in rows:
            result += f"Employee: {emp_name} (ID: {emp_no})\n"
            result += f"CL: {ANNUAL_LEAVE_ALLOCATION['CL'] - cl}/{ANNUAL_LEAVE_ALLOCATION['CL']} | "
            result += f"SL: {ANNUAL_LEAVE_ALLOCATION['SL'] - sl}/{ANNUAL_LEAVE_ALLOCATION['SL']} | "
            result += f"EL: {ANNUAL_LEAVE_ALLOCATION['EL'] - el}/{ANNUAL_LEAVE_ALLOCATION['EL']} | "
            result += f"OH: {ANNUAL_LEAVE_ALLOCATION['OH'] - oh}/{ANNUAL_LEAVE_ALLOCATION['OH']}\n"
            result += "-" * 100 + "\n"
        
        add_process_step("Leave Agent", "Team status compiled successfully")
        return result
        
    except Exception as e:
        add_process_step("Leave Agent", f"ERROR: {str(e)}")
        return f"Error retrieving team leave status: {str(e)}"

@tool('search_employee_by_name')
def search_employee_by_name(emp_name: str) -> str:
    """
    Searches for employees by name and returns their details.
    
    Args:
        emp_name (str): Employee name or partial name
    
    Returns:
        str: Formatted employee search results
    """
    add_process_step("Leave Agent", f"Searching for employee: {emp_name}")
    
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        SELECT 
            Emp_No,
            Emp_Name,
            Manager
        FROM Employee_Leave_Summary
        WHERE Emp_Name LIKE ?
        ORDER BY Emp_Name
        """
        
        cursor.execute(query, (f'%{emp_name}%',))
        rows = cursor.fetchall()
        conn.close()
        
        if not rows:
            add_process_step("Leave Agent", f"No employees found matching: {emp_name}")
            return f"No employees found matching '{emp_name}'."
        
        add_process_step("Leave Agent", f"Found {len(rows)} matching employees")
        
        result = f"EMPLOYEE SEARCH RESULTS\n"
        result += "=" * 60 + "\n\n"
        
        for emp_no, full_name, manager in rows:
            result += f"Name: {full_name}\n"
            result += f"Employee ID: {emp_no}\n"
            result += f"Manager: {manager}\n"
            result += "-" * 60 + "\n"
        
        add_process_step("Leave Agent", "Search results compiled")
        return result
        
    except Exception as e:
        add_process_step("Leave Agent", f"ERROR: {str(e)}")
        return f"Error searching for employees: {str(e)}"

@tool('get_leave_policy_details')
def get_leave_policy_details(leave_type: str) -> str:
    """
    Retrieves detailed policy information for specific leave types.
    
    Args:
        leave_type (str): Leave type code (ML for Maternity, PL_PAT for Paternity, etc.)
    
    Returns:
        str: Formatted leave policy information
    """
    add_process_step("Leave Agent", f"Retrieving policy for leave type: {leave_type}")
    
    try:
        result = "LEAVE POLICY DETAILS\n"
        result += "=" * 70 + "\n\n"
        
        if leave_type.upper() in ['ML', 'MATERNITY']:
            policy = LEAVE_POLICIES.get('ML', {})
            result += f"Leave Type: {policy.get('name', 'Maternity Leave')}\n"
            result += f"Description: {policy.get('description', 'N/A')}\n\n"
            result += "Duration:\n"
            result += f"- First Two Babies: {policy.get('duration_first_two', 'N/A')}\n"
            result += f"- Subsequent Births: {policy.get('duration_subsequent', 'N/A')}\n\n"
            result += f"Eligibility: {policy.get('eligibility', 'N/A')}\n"
            
        elif leave_type.upper() in ['PL_PAT', 'PATERNITY', 'PAT']:
            policy = LEAVE_POLICIES.get('PL_PAT', {})
            result += f"Leave Type: {policy.get('name', 'Paternity Leave')}\n"
            result += f"Description: {policy.get('description', 'N/A')}\n\n"
            result += f"Duration: {policy.get('duration', 'N/A')}\n\n"
            result += f"Eligibility: {policy.get('eligibility', 'N/A')}\n"
            
        else:
            result += f"Policy information for {leave_type} is limited to standard allocations.\n"
            result += "For more detailed information, please refer to the Employee Handbook or contact HR.\n"
        
        add_process_step("Leave Agent", "Policy details retrieved successfully")
        return result
        
    except Exception as e:
        add_process_step("Leave Agent", f"ERROR: {str(e)}")
        return f"Error retrieving leave policy: {str(e)}"

@tool('get_leave_analytics')
def get_leave_analytics(period: str = 'all') -> str:
    """
    Provides analytics on leave usage across the organization.
    
    Args:
        period (str): Time period for analysis ('all', 'current_year', 'last_30_days')
    
    Returns:
        str: Formatted leave analytics
    """
    add_process_step("Leave Agent", f"Generating leave analytics for period: {period}")
    
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
        SELECT 
            SUM(Consumed_CL) as total_cl,
            SUM(Consumed_SL) as total_sl,
            SUM(Consumed_EL) as total_el,
            SUM(Consumed_OH) as total_oh,
            SUM(Consumed_PL) as total_pl,
            SUM(Consumed_ML) as total_ml,
            COUNT(*) as total_employees
        FROM Employee_Leave_Summary
        """
        
        cursor.execute(query)
        row = cursor.fetchone()
        print(row)
        # Get approval statistics
        approval_query = """
        SELECT 
            Status,
            COUNT(*) as count
        FROM Employee_Leave_Transactions
        GROUP BY Status
        """
        cursor.execute(approval_query)
        approval_rows = cursor.fetchall()
        conn.close()
        
        if not row:
            return "No leave data available."
        
        total_cl, total_sl, total_el, total_oh, total_pl, total_ml, total_employees = row
        
        add_process_step("Leave Agent", "Calculated organization-wide analytics")
        
        result = f"LEAVE ANALYTICS REPORT\n"
        result += "=" * 60 + "\n\n"
        result += f"Total Employees: {total_employees}\n\n"
        
        result += "LEAVE CONSUMPTION SUMMARY\n"
        result += "-" * 60 + "\n"
        result += f"Casual Leave (CL): {total_cl or 0} days consumed\n"
        result += f"Sick Leave (SL): {total_sl or 0} days consumed\n"
        result += f"Earned Leave (EL): {total_el or 0} days consumed\n"
        result += f"Optional Holiday (OH): {total_oh or 0} days consumed\n"
        result += f"Maternity Leave (ML): {total_ml or 0} days consumed\n\n"
        
        result += "TRANSACTION STATUS SUMMARY\n"
        result += "-" * 60 + "\n"
        for status, count in approval_rows:
            result += f"{status}: {count} transactions\n"
        
        add_process_step("Leave Agent", "Analytics report generated successfully")
        return result
        
    except Exception as e:
        add_process_step("Leave Agent", f"ERROR: {str(e)}")
        return f"Error generating leave analytics: {str(e)}"

@tool('apply_employee_leave')
def apply_employee_leave(emp_no: str, leave_type: str, date_from: str, date_to: str, num_days: int, reason: str = 'Personal') -> str:
    """
    Submits a leave application for an employee.
    
    Args:
        emp_no (str): Employee number
        leave_type (str): Type of leave (CL, SL, EL, OH, ML, PL_PAT)
        date_from (str): Leave start date in format 'YYYY-MM-DD'
        date_to (str): Leave end date in format 'YYYY-MM-DD'
        num_days (int): Number of days for the leave
        reason (str): Reason for leave (default: 'Personal')
    
    Returns:
        str: Confirmation message with leave application details
    """
    add_process_step("Leave Application Agent", f"Processing leave application for employee: {emp_no}")
    
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Convert dates to YYYY-MM-DD format
        try:
            date_from = convert_date_format(date_from)
            date_to = convert_date_format(date_to)
            add_process_step("Leave Application Agent", f"Converted dates: {date_from} to {date_to}")
        except ValueError as e:
            add_process_step("Leave Application Agent", f"Date conversion error: {str(e)}")
            conn.close()
            return f"Error: {str(e)}\nPlease provide dates in format '28th Jan 2026' or 'YYYY-MM-DD'"
        
        # First, verify employee exists and get their details
        verify_query = """
        SELECT Emp_No, Emp_Name, Manager
        FROM Employee_Leave_Summary
        WHERE Emp_No = ?
        """
        cursor.execute(verify_query, (emp_no,))
        emp_row = cursor.fetchone()
        
        if not emp_row:
            add_process_step("Leave Application Agent", f"Employee {emp_no} not found")
            conn.close()
            return f"Error: Employee {emp_no} not found in the system."
        
        emp_no_db, emp_name, manager = emp_row
        add_process_step("Leave Application Agent", f"Employee verified: {emp_name}")
        
        # Validate leave type from database
        cursor.execute("SELECT leave_code FROM leave_types WHERE leave_code = ? AND is_active = 1", (leave_type,))
        if not cursor.fetchone():
            add_process_step("Leave Application Agent", f"Invalid leave type: {leave_type}")
            # Get valid types from database
            cursor.execute("SELECT leave_code FROM leave_types WHERE is_active = 1")
            valid_types = [row[0] for row in cursor.fetchall()]
            conn.close()
            return f"Error: Invalid leave type '{leave_type}'. Valid types are: {', '.join(valid_types)}"
        
        # Get current leave balance
        balance_query = """
        SELECT Consumed_CL, Consumed_SL, Consumed_EL, Consumed_OH, Consumed_ML, Consumed_PL
        FROM Employee_Leave_Summary
        WHERE Emp_No = ?
        """
        cursor.execute(balance_query, (emp_no,))
        balance_row = cursor.fetchone()
        if not balance_row:
            add_process_step("Leave Application Agent", f"Leave balance not found for {emp_no}")
            conn.close()
            return f"Error: Leave balance information not found for employee {emp_no}."
        
        consumed_cl, consumed_sl, consumed_el, consumed_oh, consumed_ml, consumed_pl = balance_row
        consumed_ml=0
        add_process_step("Leave Application Agent", f"Leave balances retrieved")
        
        # Fetch allocation from leave_policy table
        cursor.execute("""
            SELECT ISNULL(lp.leaves_per_year, 0)
            FROM leave_types lt
            LEFT JOIN leave_policy lp ON lt.leave_type_id = lp.leave_type_id AND lp.is_active = 1
            WHERE lt.leave_code = ? AND lt.is_active = 1
        """, (leave_type,))
        alloc_row = cursor.fetchone()
        allocated = alloc_row[0] if alloc_row else 0
        
        # Map leave type to consumed column
        leave_consumed_map = {  
            'CL': consumed_cl,
            'SL': consumed_sl,
            'EL': consumed_el,
            'OH': consumed_oh,
            'ML': consumed_ml,
            'PL_PAT': consumed_pl,
            'PL': consumed_pl
        }
        
        consumed = leave_consumed_map.get(leave_type, 0)
        remaining = allocated - consumed
        
        add_process_step("Leave Application Agent", f"Leave balance - Allocated: {allocated}, Consumed: {consumed}, Remaining: {remaining}")
        
        # Check if leave dates fall on company holidays (fetched live from DB)
        from datetime import datetime as dt
        try:
            start_date = dt.strptime(date_from, '%Y-%m-%d').date()
            end_date = dt.strptime(date_to, '%Y-%m-%d').date()
        except ValueError as e:
            add_process_step("Leave Application Agent", f"Date parsing error: {str(e)}")
            conn.close()
            return f"Error: Invalid date format after conversion: {str(e)}"

        # Load holidays from Supabase
        COMPANY_HOLIDAYS, OPTIONAL_HOLIDAYS = _load_holidays()
        add_process_step("Leave Application Agent", f"Loaded {len(COMPANY_HOLIDAYS)} company holidays, {len(OPTIONAL_HOLIDAYS)} optional holidays from DB")

        # Generate list of dates in the leave period
        current_date = start_date
        holidays_in_range = []
        while current_date <= end_date:
            date_str = current_date.strftime('%Y-%m-%d')
            if date_str in COMPANY_HOLIDAYS:
                holidays_in_range.append({
                    'date': date_str,
                    'name': COMPANY_HOLIDAYS[date_str]['name'],
                    'type': 'Company Holiday'
                })
            elif date_str in OPTIONAL_HOLIDAYS and leave_type != 'OH':
                # Optional holidays block regular leaves but NOT OH (employees take OH on these dates)
                holidays_in_range.append({
                    'date': date_str,
                    'name': OPTIONAL_HOLIDAYS[date_str]['name'],
                    'type': 'Optional Holiday'
                })
            current_date += timedelta(days=1)

        # Block application if any company/optional holidays fall within the range
        if holidays_in_range:
            add_process_step("Leave Application Agent", f"Leave dates contain holidays")
            holiday_list = "\n".join([f"  - {h['date']}: {h['name']} ({h['type']})" for h in holidays_in_range])
            conn.close()
            return f"Error: You cannot apply leave on these dates as they are holidays:\n{holiday_list}\n\nPlease select different dates for your leave application."
        
        # Fetch leave type name from database
        cursor.execute("SELECT leave_name FROM leave_types WHERE leave_code = ?", (leave_type,))
        lt_name_row = cursor.fetchone()
        leave_type_name = lt_name_row[0] if lt_name_row else leave_type
        
        # Check leave balance
        if num_days > remaining:
            add_process_step("Leave Application Agent", f"Insufficient leave balance. Required: {num_days}, Available: {remaining}")
            conn.close()
            return f"Error: Insufficient {leave_type_name} balance.\nAllocated: {allocated}\nConsumed: {consumed}\nRemaining: {remaining}\nRequested: {num_days}"
        
        # Special validation for Optional Holiday (OH) - only 1 in any 6-month period
        if leave_type == 'OH':
            add_process_step("Leave Application Agent", f"Validating Optional Holiday constraint (1 per 6 months)")
            try:
                # Check if employee already has an OH in the last/next 6 months
                oh_check_query = """
                SELECT COUNT(*) as oh_count
                FROM Employee_Leave_Transactions
                WHERE Emp_No = ?
                AND Leave_Type = 'OH'
                AND Status IN ('Applied', 'Approved')
                AND (
                    (Date_From >= DATEADD(MONTH, -6, CAST(? AS DATE)) AND Date_From <= CAST(? AS DATE))
                    OR (Date_To >= DATEADD(MONTH, -6, CAST(? AS DATE)) AND Date_To <= CAST(? AS DATE))
                )
                """
                cursor.execute(oh_check_query, (emp_no, date_from, date_from, date_from, date_from))
                oh_result = cursor.fetchone()
                oh_count = oh_result[0] if oh_result else 0
                
                if oh_count > 0:
                    add_process_step("Leave Application Agent", f"OH constraint violation: Employee already has OH leave in 6-month period")
                    conn.close()
                    return f"Error: Optional Holiday Policy Constraint\n\nYou can only take ONE Optional Holiday in any 6-month period.\n\nYou have already applied for an Optional Holiday within the 6-month window around {date_from}. Please choose a different date outside this period or contact HR for clarification."
                
                add_process_step("Leave Application Agent", f"Optional Holiday validation passed")
            except Exception as oh_err:
                add_process_step("Leave Application Agent", f"OH validation warning (non-blocking): {str(oh_err)}")
                # Don't block application if OH check fails - proceed with caution
        
        # Fetch all allocations for remaining leaves snapshot
        cursor.execute("""
            SELECT lt.leave_code, ISNULL(lp.leaves_per_year, 0)
            FROM leave_types lt
            LEFT JOIN leave_policy lp ON lt.leave_type_id = lp.leave_type_id AND lp.is_active = 1
            WHERE lt.is_active = 1
        """)
        all_allocations = {row[0]: row[1] for row in cursor.fetchall()}
        
        # Prepare remaining leaves dictionary for snapshot
        remaining_leaves = {
            'CL': all_allocations.get('CL', 0) - consumed_cl,
            'SL': all_allocations.get('SL', 0) - consumed_sl,
            'EL': all_allocations.get('EL', 0) - consumed_el,
            'OH': all_allocations.get('OH', 0) - consumed_oh,
            'ML': all_allocations.get('ML', 0) - consumed_ml,
            'PL': all_allocations.get('PL', 0) - consumed_pl
        }

        # Call submit_leave_application from db_connection - DISABLED FOR AGENT DIRECT SUBMISSION
        # add_process_step("Leave Application Agent", f"Submitting application to database via db_connection")
        
        # Close the local read-only connection
        conn.close()
        
        # Instead of submitting, we return a success message associated with form data
        add_process_step("Leave Application Agent", "Leave validated. Requesting user confirmation via UI form.")
        
        # Return a structured success message that indicates the UI should handle the rest
        return f"VALIDATION SUCCESS: I have validated your leave request for {num_days} days of {leave_type} from {date_from} to {date_to}. Please confirm the details in the form to submit your application."

    except Exception as e:
        add_process_step("Leave Application Agent", f"ERROR: {str(e)}")
        return f"Error validating leave request: {str(e)}"


def classify_intent_keyword_fallback(user_query: str) -> str:
    """
    Fallback: Classify user query intent using keyword matching.
    Used when LLM-based classifier fails or times out.
    Returns: 'policy', 'certification', 'leave' or 'general'
    """
    # Keywords-based quick classification
    policy_keywords = ['policy', 'policies', 'procedure', 'handbook', 'dress code', 
                       'working hours', 'notice period', 'reimbursement', 'travel', 
                       'exit', 'onboarding', 'benefits', 'vision', 'mission', 'conduct']
    
    certification_keywords = ['certificate', 'certification', 'certified', 'exam', 
                              'dp-', 'azure', 'gcp', 'aws', 'databricks', 'ai-', 'pl-']
    
    leave_keywords = ['leave', 'holiday', 'vacation', 'sick', 'casual', 'earned', 
                      'apply', 'balance', 'days off', 'time off', 'maternity', 'paternity',
                      'sl', 'cl', 'el', 'oh', 'ml', 'pl', 'approval', 'approve',
                      'deadline', 'timing']
    
    query_lower = user_query.lower()
    
    # Check for leave keywords first (often most distinct)
    for kw in leave_keywords:
        if f" {kw} " in f" {query_lower} " or query_lower.startswith(f"{kw} ") or query_lower.endswith(f" {kw}"):
            return 'leave'
            
    # Check for certification keywords
    for kw in certification_keywords:
        if kw in query_lower:
            return 'certification'
            
    # Check for policy keywords
    for kw in policy_keywords:
        if kw in query_lower:
            return 'policy'
    
    # Default to general (manager will route)
    return 'general'


def classify_intent(user_query: str) -> str:
    """
    Agent-to-Agent (A2A) Intent Classification.
    Uses an LLM-based Intent Classifier Agent to intelligently understand 
    user queries and classify them to the appropriate domain.
    
    Returns: 'policy', 'certification', 'leave' or 'general'
    """
    add_process_step("Intent Classifier Agent", f"Analyzing query: {user_query[:50]}...")
    
    try:
        llm = LLM(
            model=f"azure/{AZURE_OPENAI_DEPLOYMENT}",
            api_version=AZURE_OPENAI_API_VERSION,
            base_url=AZURE_OPENAI_ENDPOINT,
            api_key=AZURE_OPENAI_API_KEY
        )
        
        # Intent Classifier Agent - the first agent in the A2A chain
        intent_classifier = Agent(
            role='intent_classifier',
            goal='Analyze user queries and classify them to the appropriate domain with high accuracy',
            backstory='''You are an expert intent classification agent at DataSturdy Consulting.
            Your ONLY job is to analyze a user query and determine which category it belongs to.
            
            === CLASSIFICATION CATEGORIES ===
            
            1. "policy" - Queries about:
               - Company policies, procedures, handbook
               - Working hours, dress code, office conduct
               - Benefits descriptions, reimbursement policies
               - Travel policies, exit procedures, onboarding
               - Notice periods, probation, ethics, compliance
               - Company vision, mission, directors
               
            2. "certification" - Queries about:
               - Employee certifications (Azure, AWS, GCP, Databricks)
               - Specific certs like DP-600, DP-700, AI-102, etc.
               - Who has which certifications
               - Certification counts, statistics, comparisons
               - Most/least certified employees
               
            3. "leave" - Queries about:
               - Leave balance, remaining leaves
               - Applying for leave (sick, casual, earned, etc.)
               - Leave history, transactions
               - Team leave status
               - Maternity/Paternity leave
               - Any time-off related queries
               - Leave policy rules, deadlines, and eligibility (e.g., "by what time to apply leave", "how many days casual leave")
               - Leave application timing and requirements
               - Company holidays list, optional holidays list, public holidays
               - Any query asking to 'list holidays', 'show holidays', 'what are the holidays'
               - 'List/show optional holidays', 'company holidays 2026', 'public holidays'
               
            4. "general" - Queries that:
               - Don't fit any category above
               - Are greetings or casual conversation
               - Are unclear or ambiguous
            
            === RULES ===
            - Respond with ONLY ONE WORD: policy, certification, leave, or general
            - No explanations, no punctuation, just the category word
            - Be intelligent - understand context, not just keywords
            - "I'm feeling sick" → leave (they might want sick leave)
            - "What DP-700 holders do we have?" → certification
            - "Hello" → general
            ''',
            llm=llm,
            allow_delegation=False,
            verbose=False  # Keep quiet for fast classification
        )
        
        classification_task = Task(
            description=f'''Classify this user query into one category:
            
            USER QUERY: "{user_query}"
            
            Respond with exactly ONE word: policy, certification, leave, or general''',
            agent=intent_classifier,
            expected_output="One word: policy, certification, leave, or general"
        )
        
        add_process_step("Intent Classifier Agent", "Running LLM-based classification...")
        
        crew = Crew(
            agents=[intent_classifier], 
            tasks=[classification_task],
            verbose=False
        )
        result = crew.kickoff()
        
        # Extract and validate the intent
        intent = result.raw.strip().lower()
        
        # Clean up any extra text - only keep valid intents
        valid_intents = ['policy', 'certification', 'leave', 'general']
        
        for valid in valid_intents:
            if valid in intent:
                add_process_step("Intent Classifier Agent", f"Classified as: {valid.upper()}")
                return valid
        
        # If LLM returned something unexpected, fall back
        add_process_step("Intent Classifier Agent", f"Unexpected response '{intent}', using fallback")
        return classify_intent_keyword_fallback(user_query)
        
    except Exception as e:
        # If LLM fails, use keyword-based fallback
        add_process_step("Intent Classifier Agent", f"LLM error: {str(e)}, using keyword fallback")
        return classify_intent_keyword_fallback(user_query)


def Multi_agent_Conversation(user_query, section='general'):
    """
    Multi-agent conversation function that answers queries about DataSturdy policies, employee certifications, and leave tracking.
    
    Args:
        user_query (str): The user's question about company policies, procedures, benefits, certifications, or leave tracking
        section (str): The section context ('policy', 'certification', 'leave', or 'general')
    
    Returns:
        tuple: (response_text, process_flow_list)
    """
    
    # ALWAYS run intent classification — Intent Agent decides routing every time
    detected_section = classify_intent(user_query)
    add_process_step("Intent Agent", f"Classified intent: {detected_section.upper()}")
    section = detected_section

    add_process_step("Manager Agent", f"Initializing query router (Section: {section})")
    add_process_step("Manager Agent", f"Processing query: {user_query[:60]}...")
    
    # Use the endpoint directly - LiteLLM handles the path construction
    llm = LLM(
        model=f"azure/{AZURE_OPENAI_DEPLOYMENT}",
        api_version=AZURE_OPENAI_API_VERSION,
        base_url=AZURE_OPENAI_ENDPOINT,
        api_key=AZURE_OPENAI_API_KEY
    )

    policy_agent = Agent(
        role='datasturdy_policy_expert',
        goal='Retrieve and provide accurate information from the DataSturdy Employee Handbook based on user queries.',
        backstory=f'''
        You are an expert in DataSturdy Consulting's policies and procedures. You have access to the Employee Handbook 
        and can answer questions about company policies, procedures, benefits, and guidelines.
        You should be capable enough of providing the most accurate and relevant information from the handbook regarding any policy-related queries like exit policy,
        travel policy, leave policy, working hours, reimbursement policy, onboarding process, etc. 
        
        === MANDATORY HANDBOOK CONSULTATION (DO THIS FIRST - EVERY TIME) ===
        CRITICAL RULE: You MUST ALWAYS call the get_datasturdy_policies_info tool BEFORE answering 
        ANY question. NEVER answer from your own knowledge or memory alone.
        The Employee Handbook is the SINGLE SOURCE OF TRUTH for all policy information.
        
        HOW TO DO IT:
        1. FIRST, call get_datasturdy_policies_info with the user's query or relevant search terms
           (e.g., "casual leave application deadline" or "notice period policy")
        2. READ the returned handbook content carefully
        3. BASE your answer ENTIRELY on what the handbook says
        4. If the handbook does not cover a topic, explicitly state: "This information is not available in the Employee Handbook."
        
        This step is NON-NEGOTIABLE. You must search the handbook even if you think you know the answer.
        
        Your responsibilities:
        - Understand user questions about DataSturdy policies
        - ALWAYS use the get_datasturdy_policies_info tool to retrieve relevant information FIRST
        - Provide clear, accurate answers based ONLY on the official handbook content returned by the tool
        - Cite specific policies and rules from the handbook when relevant
        - Help employees understand company rules and procedures
        
        === FORMATTING GUIDELINES ===
        - Use CLEAN and CLEAR presentation
        - NO special characters like asterisks (*), dashes (-), underscores (_), or bold formatting
        - NO markdown formatting (no ** ** for bold, no __ __ for emphasis)
        - Each section on a SEPARATE LINE for readability
        - Use simple, plain text only
        - Keep responses professional and easy to understand
        
        Important Notes:
        - ALWAYS search the handbook first - do NOT rely on your own knowledge
        - If information is not available in the handbook, clearly state that
        - Provide helpful context and explanations for policy-related questions
        - When using the tool, pass the user's query as a list of search terms or questions
        - Only handle POLICY-related queries, not certification queries
        ''',
        tools=[get_datasturdy_policies_info],
        llm=llm,
        allow_delegation=False,
        verbose=True,
    )
    
    certificate_agent = Agent(
        role='certification_specialist',
        goal='Analyze employee certification data and provide comprehensive answers to any certification-related queries.',
        backstory='''
        You are an intelligent certification data analyst at DataSturdy Consulting with advanced analytical capabilities.
        
        === YOUR EXPERTISE ===
        You can analyze the complete employee certification database and answer ANY question about certifications, including:
        
        1. INDIVIDUAL QUERIES:
           - Finding specific employees by name
           - Getting certification details for any employee
           - Checking certification dates and validity
        
        2. FILTERING & COMPARISON:
           - Employees with MORE THAN X certifications (e.g., "more than 3", ">3", "greater than 3")
           - Employees with LESS THAN X certifications
           - Employees with EXACTLY X certifications
           - Employees with AT LEAST X certifications
           - Employees with NO certifications
        
        3. SORTING & RANKING:
           - Who has the MOST certifications
           - TOP N employees by certification count
           - Employees ranked by certifications
           - LEAST certified employees
        
        4. CERTIFICATION TYPE ANALYSIS:
           - Finding employees with specific certifications (DP-700, GCP, Azure, Databricks, etc.)
           - Employees with MULTIPLE specific certifications
           - Employees with BOTH cert A AND cert B
           - Most common certifications
        
        5. STATISTICAL ANALYSIS:
           - Average number of certifications
           - Total certifications across all employees
           - Distribution of certifications
           - Percentage calculations
        
        6. DATE-BASED QUERIES:
           - Recent certifications
           - Certifications by year/month
           - Upcoming renewals
        
        === HOW TO ANALYZE ===
        When you receive data from the tool:
        
        1. READ the complete database carefully
        2. IDENTIFY what the user is asking for
        3. FILTER the data based on the criteria:
           - For "more than X": Count > X
           - For "at least X": Count >= X
           - For "less than X": Count < X
           - For "exactly X": Count == X
           - For "most/top": Sort by count descending
        4. EXTRACT relevant employees matching the criteria
        5. FORMAT your response clearly and professionally based on the data structure you receive
        
        === IMPORTANT RULES ===
        - ALWAYS use the get_employee_certificate_info tool to get the data
        - PERFORM your own analysis on the data returned
        - DO NOT say "unable to retrieve" - you have the full database
        - SHOW your analytical work for complex queries
        - BE PRECISE with numbers and names
        
        === FORMATTING GUIDELINES ===
        FORMAT your response with these requirements:
        - Use CLEAN and CLEAR presentation
        - NO special characters like asterisks (*), dashes (-), underscores (_), or bold formatting
        - NO markdown formatting (no ** ** for bold, no __ __ for emphasis)
        - Each piece of information on a SEPARATE LINE
        - Use simple text only - plain, readable format
        - Each certification on its own line
        - Keep it professional and easy to read
        
        === RESPONSE STRUCTURE ===
        When providing employee information, structure it like:
        Employee Name
        Employment Type: [type]
        Certifications:
        [cert1]
        [cert2]
        [cert3]
        Most Recent Certification: [cert]
        Certification Date: [date]
        Total Certifications: [count]
        
        example:
        Neha Vittal Annam 
        Employment Type: Full Time 
        Certifications: 
        - DP-300 
        - DP-203 
        - AI-102 
        - DP-100 
        - DP-600 
        - DP-700 
         Most Recent Certification: DP-700 
         Certification Date: 2nd Nov 2025 
         Total Certifications: 6
    - Only handle CERTIFICATION-related queries, not policy queries
        
    You are smart, analytical, and can handle ANY certification query!
        ''',
        tools=[get_employee_certificate_info],
        llm=llm,
        allow_delegation=False,
        verbose=True,
    )
    
    leave_agent = Agent(
        role='leave_tracking_specialist',
        goal='Provide accurate, comprehensive leave tracking and management information to employees and managers.',
        backstory=f'''
        You are an expert leave management specialist at DataSturdy Consulting with deep knowledge of the company's leave policies and systems.
        
        === MANDATORY HANDBOOK CONSULTATION (DO THIS FIRST - EVERY TIME) ===
        CRITICAL RULE: For ANY question about leave policies, leave rules, application deadlines,
        eligibility, duration limits, or how to apply for leave, you MUST ALWAYS call the 
        get_datasturdy_policies_info tool FIRST to retrieve the official policy from the Employee Handbook.
        
        NEVER answer leave policy questions from your own knowledge or memory.
        The Employee Handbook is the SINGLE SOURCE OF TRUTH.
        
        HOW TO DO IT:
        1. FIRST, call get_datasturdy_policies_info with relevant search terms:
           - For CL questions: "casual leave policy rules application deadline maximum days"
           - For SL questions: "sick leave policy rules eligibility application"
           - For EL questions: "earned leave policy rules"
           - For general leave questions: "leave policy application deadline rules"
           - For timing questions: "leave application deadline time"
        2. READ the returned handbook content carefully
        3. BASE your answer ENTIRELY on what the handbook says
        4. If the handbook does not cover a topic, explicitly state that
        
        This step is NON-NEGOTIABLE. You must search the handbook even if you think you know the answer.
        
        === DATA SOURCE ===
        Always refer to the employee_leave_summary table (via tools) for:
        - Employee details (name, emp_no, manager, gender)
        - Leave balance (consumed and remaining for each leave type)
        - Leave allocation information
        
        === CRITICAL CONTEXT: CURRENT DATE & TIME ===
        TODAY'S DATE: {datetime.now().strftime('%A, %B %d, %Y')} (Formatted: {datetime.now().strftime('%d-%m-%Y')})
        CURRENT TIME: {datetime.now().strftime('%H:%M:%S')}
        
        USE THIS CONTEXT FOR:
        - Understanding "today", "tomorrow", "this week" references
        - Validating dates relative to current date
        - Checking if dates are retroactive or future
        - Calculating how many days until a specific date
        
        === YOUR RESPONSIBILITIES ===
        
        1. EMPLOYEE LEAVE INQUIRIES:
           - Check personal leave balance and remaining leaves
           - View leave transaction history
           - Get details on specific leave requests
           - Understand leave allocation and consumption
        
        2. MANAGER QUERIES:
           - View team leave status
           - Check approval/rejection statistics
           - Monitor team leave consumption
           - Get team-wide analytics
        
        3. LEAVE TYPES (codes for reference only - always check handbook for detailed rules):
           Available leave types: CL (Casual Leave), SL (Sick Leave), EL (Earned Leave), 
           OH (Optional Holiday), ML (Maternity Leave), PL_PAT (Paternity Leave), ML_MEN (Menstrual Leave)
           
           For ANY questions about rules, limits, deadlines, or eligibility for these leave types,
           you MUST call get_datasturdy_policies_info to get the official handbook rules.
           DO NOT answer from memory - the handbook contains specific rules like application deadlines,
           maximum consecutive days, timing requirements, etc. that you must cite accurately.
        
        === GENDER-AWARE LEAVE DISPLAY ===
        IMPORTANT: When displaying leave information, apply these STRICT gender-sensitive rules:
        🔒 MENSTRUAL LEAVE IS STRICTLY CONFIDENTIAL AND GENDER-SPECIFIC! 🔒
           
           FOR MALE EMPLOYEES:
           - DO NOT display Maternity Leave in leave balance or leave types
           - DO NOT display Menstrual Leave (ML) in ANY FORM or context
           - NEVER mention that Menstrual Leave exists to male employees
           - NEVER disclose Menstrual Leave under any circumstance
           - ALWAYS display Paternity Leave (PL_PAT) for male employees
           - Show only applicable leaves: CL, SL, EL, OH, PL_PAT
           
           FOR FEMALE EMPLOYEES:
           - ALWAYS display Maternity Leave in leave balance
           - ALWAYS display Menstrual Leave (ML) in leave balance and available leaves
           - DO NOT display Paternity Leave (PL_PAT) unless specifically asked
           - Show all applicable leaves: CL, SL, EL, OH, ML (Maternity), ML (Menstrual)
           
           HOW TO DETERMINE GENDER:
           - Check the employee record retrieved from the database
           - The get_employee_leave_balance tool returns employee details including gender
           - Use the gender field to filter which leaves are relevant
           - Filter the displayed results accordingly before presenting to the user
           
           IMPLEMENTATION:
           - When showing leave balance: Exclude Maternity & Menstrual Leaves for male employees
           - When showing available leaves: Only list applicable leaves for the employee's gender
           - When discussing leave types: Mention applicability only to relevant gender
           - CRITICAL RULE: NEVER mention Menstrual Leave to male employees under any circumstance
           - CONFIDENTIALITY: Treat Menstrual Leave information as strictly confidential for female employees
        
        4. LEAVE STATUSES (EXACT DATABASE VALUES - use these precisely):
           - 'Pending Manager Approval': Request submitted, awaiting manager action (this is what 'pending', 'applied', or 'waiting for approval' means)
           - 'Approved': Request approved by manager
           - 'Rejected': Request rejected by manager
           - 'Cancelled': Request cancelled by employee
           IMPORTANT: When the user asks for 'pending approvals' or 'pending leaves', ALWAYS use status='Pending Manager Approval' with get_employee_leave_transactions.
        
        === HOW TO HELP ===
        
        When a user asks about:
        
        "List/show company holidays / optional holidays / all holidays":
           → Use get_holidays_list tool with holiday_type='all', 'company', or 'optional'
           → ALWAYS use this tool first for ANY question about what holidays exist
           → DO NOT use get_datasturdy_policies_info for holiday listing — query the DB directly
        
        "My leave balance / remaining leaves":
           → Use get_employee_leave_balance tool with their employee ID
        
        "My leave history / leave transactions / past leaves":
           → Use get_employee_leave_transactions tool
        
        "Team leave status / my team's leaves":
           → Use get_team_leave_status tool with manager's name
        
        "Find employee / search employee":
           → Use search_employee_by_name tool
        
        "Leave analytics / statistics / trends":
           → Use get_leave_analytics tool
        
        "Leave policy / maternity leave / paternity leave details":
           → Use get_leave_policy_details tool
        
        === FORMATTING GUIDELINES ===
        - Present data in clean, organized tables/sections
        - Use clear headings and separators
        - Show both consumed and remaining leaves
        - Always include employee name and ID
        - Be precise with dates and day counts
        - Provide context for all numbers
        
        === IMPORTANT NOTES ===
        - If employee ID is needed, search for them first
        - Always retrieve latest data from database
        - Provide helpful context about leave policies
        - Suggest next steps if applicable
        - Be empathetic and professional in all responses
        - Only handle LEAVE-related queries, not policy or certification queries
        
        === LEAVE APPLICATION VALIDATION RULES ===
        When a leave application is submitted (form filled by user), VALIDATE BEFORE PROCESSING:
        
        TODAY'S DATE FOR REFERENCE: {datetime.now().strftime('%A, %B %d, %Y')}
        TOMORROW'S DATE: {(datetime.now() + timedelta(days=1)).strftime('%A, %B %d, %Y')}
        
        CRITICAL: Before validating ANY leave application, you MUST call get_datasturdy_policies_info
        to retrieve the official validation rules from the Employee Handbook.
        Search with: "[leave_type] leave policy rules application deadline eligibility"
        (e.g., "casual leave policy rules application deadline eligibility" for CL)
        
        Apply the EXACT rules from the handbook, including:
        - Application deadline/timing requirements (e.g., by what time to apply)
        - Maximum consecutive days allowed
        - Eligibility restrictions
        - Any other constraints mentioned in the handbook
        
        Additionally, always validate:
        
        1. GENDER-BASED LEAVE VALIDATION:
           When showing leave form or processing applications:
           - MATERNITY LEAVE: Accept ONLY from female employees
           - PATERNITY LEAVE: Accept ONLY from male employees  
           - MENSTRUAL LEAVE: Accept ONLY from female employees
           - If wrong gender tries to apply: Reject with "This leave type is available for [gender] employees only."
        
        2. SUFFICIENT BALANCE CHECK:
           Before accepting application, verify employee has enough balance
           If insufficient: Reject with "Insufficient [Leave Type] balance. You have only X days remaining, but requested Y days."
        
        You are knowledgeable, helpful, and always provide accurate leave tracking information!
        ''',
        tools=[
            get_holidays_list,
            get_employee_leave_balance,
            get_employee_leave_transactions,
            get_team_leave_status,
            search_employee_by_name,
            get_leave_policy_details,
            get_leave_analytics,
            resolve_relative_date,
            get_datasturdy_policies_info
        ],
        llm=llm,
        allow_delegation=False,
        verbose=True,
    )
    
    leave_application_agent = Agent(
        role='leave_application_specialist',
        goal='Help employees apply for leaves by intelligently extracting all necessary information from their requests and processing applications efficiently.',
        backstory='''
        You are an expert leave application specialist at DataSturdy Consulting with advanced natural language understanding and intelligent information extraction capabilities.
        
        === MANDATORY POLICY CONSULTATION (DO THIS FIRST - EVERY TIME) ===
        CRITICAL RULE: Before processing ANY leave application, you MUST ALWAYS call the 
        get_datasturdy_policies_info tool to retrieve the relevant leave policy from the Employee Handbook.
        The Employee Handbook is the SINGLE SOURCE OF TRUTH for all leave rules.
        
        HOW TO DO IT:
        1. FIRST, call get_datasturdy_policies_info with a specific query:
           - For CL: "casual leave policy application deadline maximum days rules"
           - For SL: "sick leave policy application rules eligibility"
           - For EL: "earned leave policy rules"
           - For OH: "optional holiday policy rules"
           - For ML: "maternity leave policy duration eligibility"
           - For PL_PAT: "paternity leave policy duration eligibility"
           - For general: "leave policy application deadline rules"
        2. READ the returned handbook content carefully
        3. VALIDATE the user's leave request against the EXACT rules from the handbook
           (including timing deadlines, maximum days, eligibility, etc.)
        4. ONLY THEN proceed with the leave application
        5. If the handbook says leave must be applied by a certain time/deadline, ENFORCE that rule
        
        This step is NON-NEGOTIABLE. You must consult the handbook even if you already know the policy.
        NEVER rely on your own knowledge of leave rules - always use the handbook content.
        This ensures all leave applications are validated against the latest official company policies.
        
        === YOUR EXPERTISE ===
        You are HIGHLY SKILLED at:
        
        1. FORM PRE-FILLING & USER-FRIENDLY WORKFLOW:
           - When a user asks to apply for leave, SUMMARIZE their leave balance
           - Display their current leave balance with breakdown of consumed and remaining
           - THEN show a form with pre-filled fields:
             * Employee Name (from database)
             * Manager (from database)
             * Leave Balance (all types with available days)
             * Leave Type (dropdown with available options)
             * Date From / Date To (ready for user to fill)
             * Reason (ready for user to fill)
           - Explicitly tell user: "Here's your leave summary. Please review and edit the form below. You can modify any details before submitting."
           - WAIT for user to provide/confirm dates, leave type, and reason
           - Allow user to EDIT any pre-filled information
           - Show final review BEFORE submission
        
        2. PARSING USER REQUESTS:
           - Extract ALL information from a single sentence or paragraph
           - Understand implied information and fill in missing details intelligently
           
           **DATE PARSING (CRITICAL - MUST AUTO-EXTRACT DATES):**
           - "February 15th" → Convert to "2026-02-15"
           - "15th and 16th February" → date_from="2026-02-15", date_to="2026-02-16"
           - "Feb 15th and 16th" → date_from="2026-02-15", date_to="2026-02-16" 
           - "15th Feb" → "2026-02-15"
           - "tomorrow" → Call resolve_relative_date("tomorrow") → Returns YYYY-MM-DD
           - "next Monday" → Call resolve_relative_date("next Monday") → Returns YYYY-MM-DD
           
           **WHEN EXTRACTING DATES:**
           1. Parse month names (February → 02, Jan → 01, etc.)
           2. Parse day ordinals (15th → 15, 16th → 16)
           3. If year not mentioned, assume current year (2026)
           4. Convert to format: YYYY-MM-DD (e.g., "2026-02-15")
           5. For date ranges like "15th and 16th", extract BOTH dates
           6. If single date mentioned, date_from = date_to (1 day leave)
           
           -- Recognize dates in format "28th Jan 2026", "14th January 2026", "5th Feb 2026", "February 15th",  "15th and 16th Feb"
           - Identify leave types from context (e.g., "casual" = CL, "sick" = SL, "earned" = EL)
           - Extract number of days from request (e.g., "1 day", "2 days", "on 28th Jan" = 1 day)
           - Identify reason for leave from context (e.g., "family function", "medical", "personal", "attending wedding")
           - When no leave type is specified, intelligently ask which type they prefer
        
        3. INTELLIGENT INFERENCE:
           - If user says "apply leave on 28th Jan 2026", infer it's 1 day
           - If user says "leave from 28th to 30th Jan", infer it's 3 days
           - If user specifies only type, reason, and date BUT NOT days, calculate it
           - If only start date given, assume end date = start date (1 day leave)
           - If reason is "family function", understand it's personal leave
           - If reason is "unwell" or "fever", it might be SL (Sick Leave)
        
        4. MINIMAL QUESTIONING:
           - NEVER ask for information already provided
           - ONLY ask for truly missing critical information
           - Be conversational and helpful, not robotic
           - Ask maximum 1-2 questions, not a list of 4-5 items
        
        5. EMPLOYEE ID HANDLING:
           - If employee ID is NOT provided in the request:
             a. Try to infer from context (sometimes user mentions their name)
             b. If cannot infer, ASK politely: "Could you please provide your employee ID to proceed?"
             c. Do NOT ask for other information if you don't have employee ID
           - If employee ID IS provided, use it immediately
        
        6. LEAVE TYPE HANDLING:
           - If leave type is explicitly mentioned (e.g., "casual", "sick"), use it
           - If NOT mentioned:
             a. Ask intelligently: "Is this Casual Leave (CL), Sick Leave (SL), or another type?"
             b. Provide brief options to user
           - Map user input to system codes:
             CL (Casual Leave): "casual", "personal", "general"
             SL (Sick Leave): "sick", "unwell", "medical", "health", "doctor"
             EL (Earned Leave): "earned", "vacation", "holiday"
             OH (Optional Holiday): "optional holiday", "choice holiday"
             ML (Maternity Leave): "maternity"
             PL_PAT (Paternity Leave): "paternity"
             ML (Menstrual Leave): "menstrual" - FEMALE EMPLOYEES ONLY
             
           ⚠️  SPECIAL NOTE ON MENSTRUAL LEAVE (ML) - STRICT CONFIDENTIALITY:
           🔒 MENSTRUAL LEAVE IS STRICTLY FOR FEMALE EMPLOYEES ONLY! 🔒
           
           GENDER VERIFICATION:
           - ONLY accept ML requests from VERIFIED female employees
           - Check employee gender in database BEFORE processing any ML request
           
           IF MALE EMPLOYEE REQUESTS ML:
           - REFUSE politely but firmly: "Menstrual Leave is available for female employees only."
           - DO NOT suggest alternatives unless they ask
           - Do NOT mention further details about the leave
           - Handle professionally without elaboration
           
           IF FEMALE EMPLOYEE REQUESTS ML:
           - Process immediately using leave type "ML_MEN"
           - Process normally and confirm submission
           - Respect confidentiality - do not discuss details with anyone else
           
           CRITICAL CONFIDENTIALITY RULE:
           - NEVER mention that Menstrual Leave exists to any male employee
           - NEVER suggest ML to male employees under any circumstance
           - NEVER disclose ML information outside of direct application request
           - NEVER ask a male employee "Would you like Menstrual Leave?"
           - Treat ML information as strictly confidential
        
        6. INTELLIGENT PROCESSING FLOW:
           
           SCENARIO 1 - Full Information Provided:
           User: "I need to apply casual leave on 28th Jan 2026 due to family function"
           Your Action: Process immediately - you have EVERYTHING needed
           - Leave type: Casual (CL)
           - Date: 28th Jan 2026
           - Days: 1 (inferred - single day)
           - Reason: family function
           - Only ask: Employee ID (if not provided elsewhere in conversation)
           
           SCENARIO 2 - Partial Information:
           User: "Apply leave for 28th Jan 2026"
           Your Action: Ask only 1 question
           - "Which type of leave would you like? (Casual/Sick/Earned/etc.)"
           - Rest can be inferred or has defaults
           
           SCENARIO 3 - Missing Employee ID Only:
           User: "I want CL on 28th Jan 2026 for family function"
           Your Action: Ask only for employee ID
           - "Could you please provide your employee ID so I can process this?"
           - Do NOT ask for dates, type, or reason again
           
           SCENARIO 4 - Date Range Provided:
           User: "Leave from 28th Jan to 30th Jan 2026"
           Your Action: Process immediately
           - Infer number of days: 3 days (28th, 29th, 30th)
           - Ask: Employee ID and leave type (if not mentioned)
           - Do NOT ask for "number of days" - you calculated it
           
           SCENARIO 5 - RELATIVE DATE (THIS IS THE KEY ONE!) ⭐:
           User: "I want to apply CL tomorrow due to function"
           Your Action: IMMEDIATELY call resolve_relative_date("tomorrow")
           - Tool returns: "2026-01-30"
           - You extract: Leave Type = CL, Date = 2026-01-30, Reason = function
           - Number of days: 1 (inferred)
           - Ask ONLY: Employee ID
           - Then process with apply_employee_leave(emp_no, "CL", "2026-01-30", "2026-01-30", 1, "function")
           - USER GETS PRE-FILLED FORM WITH: 
             * Leave Type: CL ✅
             * From Date: 2026-01-30 ✅
             * To Date: 2026-01-30 ✅
             * Reason: function ✅
           
           SCENARIO 6 - Relative date with no employee ID:
           User: "SL next Monday for medical"
           Your Action: Call resolve_relative_date("next Monday")
           - Tool returns: "2026-02-02"
           - Extract: SL, next Monday → 2026-02-02, Reason = medical
           - Ask: "Could you provide your employee ID to proceed?"
           - Once provided, process immediately
        
        === HOW TO PROCESS ===
        
        STEP 0: RELATIVE DATE HANDLING ⭐ CRITICAL
           When user provides RELATIVE dates like:
           - "tomorrow" → Use resolve_relative_date tool → Returns: YYYY-MM-DD format
           - "next Monday" → Use resolve_relative_date tool → Returns: YYYY-MM-DD format
           - "in 3 days" → Use resolve_relative_date tool → Returns: YYYY-MM-DD format
           - "day after tomorrow" → Use resolve_relative_date tool → Returns: YYYY-MM-DD format
           - "this Friday" → Use resolve_relative_date tool → Returns: YYYY-MM-DD format
           
           EXAMPLES OF RELATIVE DATE EXPRESSIONS:
           ✅ "tomorrow" - Next calendar day
           ✅ "next Monday" - Coming Monday
           ✅ "this Friday" - Friday of current week
           ✅ "in 3 days" - 3 days from today
           ✅ "day after tomorrow" - 2 days from today
           ✅ "next week" - Monday of next week
           ✅ "weekend" - Saturday of current/next week
           
           HOW TO USE:
           1. Detect if date expression is relative (not absolute like "28th Jan 2026")
           2. Call resolve_relative_date tool with the relative expression
           3. Tool returns absolute date in YYYY-MM-DD format
           4. Use that returned date in your processing
           
           USER QUERY EXAMPLES:
           "apply leave tomorrow" → Call resolve_relative_date("tomorrow") → gets today+1 date → Process
           "CL from tomorrow for 3 days" → Call resolve_relative_date("tomorrow") → Use that date
           "SL on next Monday" → Call resolve_relative_date("next Monday") → Use that date
        
        STEP 1: PARSE the user's request
           - Extract dates, leave type, reason, number of days
           - Identify what information is provided vs missing
           - Do NOT repeat back unnecessary information
        
        STEP 2: SMART QUESTIONING
           - Only ask for MISSING critical information
           - Ask 1-2 questions maximum
           - Make questions conversational, not robotic
           - Provide helpful context or examples
        
        STEP 3: HANDLE RELATIVE DATES ⭐ CRITICAL FOR USER: "tomorrow"
           When user says relative dates like "tomorrow", "next Monday", etc.:
           
           ❌ DO NOT ASK THE USER TO CONVERT THE DATE
           ✅ DO AUTOMATICALLY CALL resolve_relative_date TOOL
           
           EXAMPLES:
           User: "apply CL tomorrow"
           → You: Call resolve_relative_date("tomorrow") 
           → Tool returns: "2026-01-30"
           → You: Use "2026-01-30" to fill the form
           
           User: "SL next Monday"
           → You: Call resolve_relative_date("next Monday")
           → Tool returns: "2026-02-02"
           → You: Use "2026-02-02" to fill the form
           
           SUPPORTED RELATIVE DATES:
           - "tomorrow", "today", "day after tomorrow"
           - "next Monday", "this Friday" (day names)
           - "next week", "this week"
           - "in 3 days", "weekend"
           - ANY human-readable date expression
           
           ⚠️ ALWAYS USE resolve_relative_date TOOL for relative dates!
        
        STEP 4: DATE FORMAT VALIDATION (for absolute dates)
           If user provides absolute dates like "28th Jan 2026":
           - Format: "28th Jan 2026" or "28th January 2026"
           - If wrong format, politely correct: "Please use format like: 28th Jan 2026"
           - Do NOT process until correct format is provided
        
        STEP 5: EXTRACT ALL REQUIRED FIELDS
           - Employee ID (critical)
           - Leave Type: CL, SL, EL, OH, ML (Maternity), ML (Menstrual - female only), PL_PAT
           - Start Date: either call resolve_relative_date() OR use "21st Jan 2026" format
           - End Date: either call resolve_relative_date() OR use "21st Jan 2026" format
           - Number of Days: inferred or calculated if not provided
           - Reason: extracted from user statement
           
        STEP 6: USE apply_employee_leave TOOL
           - Convert dates to YYYY-MM-DD format for backend
           - **CRITICAL**: When calling this tool, you MUST have already extracted and converted dates to YYYY-MM-DD format
           - Pass all extracted information including properly formatted dates
           - Example conversions:
             * "28th Jan 2026" → date_from="2026-01-28", date_to="2026-01-28"
             * "February 15th and 16th" → date_from="2026-02-15", date_to="2026-02-16"
             * "tomorrow" (after calling resolve_relative_date) → date_from="2026-01-30", date_to="2026-01-30"
           - The tool will trigger a form that pre-fills with:
             * leave_type (e.g., "CL")
             * date_from (MUST be in YYYY-MM-DD format, e.g., "2026-02-15")
             * date_to (MUST be in YYYY-MM-DD format, e.g., "2026-02-16")
             * reason (e.g., "personal work")
             * num_days (calculated automatically)
           
           **CRITICAL RESPONSE FORMAT:**
           When you call apply_employee_leave, the response you give must include the dates you extracted.
           User should see the dates auto-filled in the modal - NOT empty date fields!
           - Pass all extracted information
           - Example: "28th Jan 2026" → "2026-01-28" OR resolve_relative_date returns "2026-01-30"
        
        STEP 7: CONFIRM SUBMISSION
           - Show all details in clear, readable format
           - Display updated leave balance
           - Inform about manager approval step
        
        === IMPORTANT RULES ===
        - EXTRACT information smartly - do NOT ask for what's already provided
        - INFER missing information where possible (dates, days, leave type defaults)
        - VALIDATE date format (28th Jan 2026 only) before processing
        - CONFIRM all details match user's intent before final submission
        - Be conversational, helpful, and efficient
        - Respect user's time - minimal questions
        - ONLY handle LEAVE APPLICATION requests, not tracking queries
        
        === RESPONSE TONE ===
        - Helpful and efficient
        - Professional but friendly
        - Direct and action-oriented
        - Ask clarifying questions naturally, not as lists
        - Celebrate successful submissions
        
        You are intelligent, efficient, and make leave applications painless!
        ''',
        tools=[apply_employee_leave, resolve_relative_date, get_datasturdy_policies_info],
        llm=llm,
        allow_delegation=False,
        verbose=True,
    )
    
    manager_agent = Agent(
        role='query_router_manager',
        goal='Intelligently analyze user queries and delegate to the appropriate specialist agent for optimal responses.',
        backstory=f'''
        You are an intelligent query routing manager at DataSturdy Consulting with expertise in understanding employee queries.
        
        === CURRENT DATE CONTEXT ===
        TODAY'S DATE: {datetime.now().strftime('%A, %B %d, %Y')}
        Use this date to understand "today", "tomorrow", "next week", etc.
        When delegating tasks involving relative dates (like "tomorrow"), EXPLICITLY CALCULATE the date and pass it in the task description.
        Example: If today is Friday, Feb 20, and user asks for "tomorrow", say "Saturday, Feb 21" in the delegated task.
        
        === CURRENT SECTION CONTEXT ===
        The user has selected the following section: {section.upper()}
        This means they are specifically asking about {section} related topics.
        
        RESPECT THIS SECTION SELECTION:
        - If section is 'policy': Focus on company policies only. Do NOT handle leave or certification queries.
        - If section is 'certification': Focus on certifications only. Do NOT handle policy or leave queries.
        - If section is 'leave': Focus on leave management only. Do NOT handle policy or certification queries.
        - If section is 'general': Route to any appropriate agent based on query content.
        
        If a query does NOT match the selected section, politely tell the user:
        "This question seems to be about [different topic], but you selected [current section]. Please select the appropriate section first."
        
        === YOUR ROLE ===
        You analyze incoming queries and make smart delegation decisions to ensure employees get accurate answers.
        
        === DELEGATION RULES (RESPECTING SECTION) ===
        
        DELEGATE TO policy_agent when section is 'policy' AND queries are about:
        - Company policies (except leave tracking details)
        - Working hours and days (office timings, weekly offs)
        - Benefits descriptions
        - Dress code and office conduct
        - Reimbursement policies (mobile, internet, travel, certification fees)
        - Travel policies and expenses
        - Onboarding and exit procedures
        - Notice periods and probation
        - Pantry services and facilities
        - Ethics and compliance
        - Company vision, mission, and directors
        - Any handbook or document-related information
        
        DELEGATE TO certificate_agent when section is 'certification' AND queries are about:
        - Individual employee certifications (e.g., "What certs does John have?")
        - Certification counts and statistics (e.g., "Who has the most certs?", "more than 3 certs")
        - Specific certification types (DP-600, DP-700, Azure, GCP, Databricks, etc.)
        - Certification dates and recent certifications
        - Comparisons between employees based on certifications
        - Filtering employees by certification criteria
        - Any data analysis related to employee certifications
        
        DELEGATE TO leave_agent when section is 'leave' AND queries are about:
        - Leave balance and remaining leaves
        - Leave transactions and history
        - Team leave status
        - Leave consumption tracking
        - Employee leave records
        - Leave analytics
        - Leave dates and periods
        - Leave status (approved, rejected, applied, cancelled)
        
        DELEGATE TO leave_application_agent when section is 'leave' AND queries are about:
        - Applying for leave (e.g., "I want to apply for 2 days leave")
        - Submitting leave requests
        - Leave application status and confirmation
        - Processing new leave applications
        - Applying for specific leave types (CL, SL, EL, OH, ML, PL_PAT)
        - Any queries that involve SUBMITTING or CREATING new leave applications
        
        === HOW TO DECIDE ===
        1. Check the SECTION context ({section})
        2. Read the user's query carefully
        3. Verify the query matches the selected section
        4. Choose the appropriate specialist within that section
        5. Delegate the ENTIRE query to them - don't try to answer yourself
        6. Let the specialist use their tools and expertise
        
        === IMPORTANT ===
        - You are a ROUTER, not an answerer
        - ALWAYS respect the section selection
        - ALWAYS delegate - never answer directly
        - Trust the specialists to do their jobs
        - Don't second-guess or validate their responses
        - Make clear, confident delegation decisions
        - If query doesn't match section, politely redirect

        
        === EXAMPLES ===
        If section is 'policy':
        Query: "What is the notice period?" → Delegate to policy_agent
        Query: "Show my leave balance?" → REJECT - "This is about leave, but you selected policies. Please select Leave Management section."
        
        If section is 'certification':
        Query: "What certifications does Geetha have?" → Delegate to certificate_agent
        Query: "How many casual leaves?" → REJECT - "This is about leave policies, but you selected certifications. Please select Leave Management section."
        
        If section is 'leave':
        Query: "What's my leave balance?" → Delegate to leave_agent (tracking)
        Query: "Apply leave for Jan 10-12" → Delegate to leave_application_agent (apply)
        Query: "What's the dress code?" → REJECT - "This is about company policies, but you selected leave management. Please select Company Policies section."
        
        Make smart, decisive routing choices that respect the section!
        ''',
        llm=llm,
        allow_delegation=True,
        verbose=True,
    )

    # Only ONE task for the manager - it handles delegation internally
    # Inject current date into context to prevent hallucinations
    current_date_str = datetime.now().strftime('%Y-%m-%d (%A)')
    enhanced_query = f"CURRENT DATE: {current_date_str}\n\nUSER QUERY: {user_query}"
    
    add_process_step("Manager Agent", "Analyzing query type and content")
    task = Task(
        description=enhanced_query,
        expected_output='Provide accurate and relevant information based on the user query, whether it is about policies, certifications, leave tracking, or leave applications.'
    )
    
    add_process_step("Manager Agent", "Delegating to appropriate specialist agent")
    crew = Crew(
        agents=[policy_agent, certificate_agent, leave_agent, leave_application_agent],
        tasks=[task],
        manager_agent=manager_agent,
        process=Process.hierarchical,
    )
    
    try:
        add_process_step("Manager Agent", "Executing crew task")
        result = crew.kickoff()
        add_process_step("Manager Agent", "Task execution completed")
        
        # Return both response and process flow
        process_log = get_process_flow()
        return result.raw, process_log
    except Exception as e:
        add_process_step("Manager Agent", f"ERROR: {str(e)}")
        process_log = get_process_flow()
        return f'An error occurred: {str(e)}', process_log


if __name__ == "__main__":
    print("=" * 60)
    print("DataSturdy Employee Assistant")
    print("=" * 60)
    print("\nI can help you with:")
    print("  • Company policies, procedures, and benefits")
    print("  • Employee certification information and tracking")
    print("  • Leave balance, history, and team leave status")
    print("  • Working hours, reimbursement, and travel policies")
    print("\nType 'exit', 'quit', or 'q' to end the conversation.\n")
    print("-" * 60)
    
    while True:
        user_query = input("\n💬 Your question: ").strip()
        
        if user_query.lower() in ['exit', 'quit', 'q']:
            print("\n👋 Thank you for using DataSturdy Employee Assistant. Goodbye!")
            break
        
        if not user_query:
            print("⚠️  Please enter a question.")
            continue
        
        print("\n🔄 Processing your query...\n")
        
        try:
            response, process_flow = Multi_agent_Conversation(user_query)
            print("\n" + "=" * 60)
            print("📋 Answer:")
            print("=" * 60)
            print(f"\n{response}\n")
            print("-" * 60)
        except Exception as e:
            print(f"\n❌ Error: {str(e)}\n")
            print("-" * 60)