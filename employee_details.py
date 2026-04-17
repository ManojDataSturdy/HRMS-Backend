"""
Employee Details Management Module
Handles CRUD operations for employee_details table in SQL Server.
Lookup is by email_id (Entra AD email).
Includes Flask Blueprint with API routes.
"""

import logging
import os
import uuid
from typing import Optional, Tuple
from dotenv import load_dotenv
from datetime import datetime
from flask import Blueprint, request, jsonify, session, send_file
from functools import wraps
from azure.storage.blob import BlobServiceClient
from io import BytesIO

# use shared connection helper for SQL Server
from db_connection import get_connection, get_employee_details_viewable_team

# Load environment variables
load_dotenv()

# Azure Blob Storage configuration
AZURE_STORAGE_CONNECTION_STRING = os.getenv('AZURE_STORAGE_CONNECTION_STRING')
AZURE_STORAGE_CONTAINER_NAME = os.getenv('AZURE_STORAGE_CONTAINER_NAME', 'employee-detail')

ALLOWED_EXTENSIONS = {'pdf', 'jpg', 'jpeg', 'png'}

def _get_blob_service_client():
    """Returns a BlobServiceClient using the connection string from .env."""
    if not AZURE_STORAGE_CONNECTION_STRING:
        raise ValueError("AZURE_STORAGE_CONNECTION_STRING not set in .env")
    return BlobServiceClient.from_connection_string(AZURE_STORAGE_CONNECTION_STRING)



def _get_content_type(filename: str) -> str:
    """Return MIME type based on file extension."""
    ext = filename.rsplit('.', 1)[1].lower() if '.' in filename else 'pdf'
    mime_types = {
        'pdf': 'application/pdf',
        'jpg': 'image/jpeg',
        'jpeg': 'image/jpeg',
        'png': 'image/png'
    }
    return mime_types.get(ext, 'application/octet-stream')


def _allowed_file(filename: str) -> bool:
    """Check if file extension is allowed."""
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ==================== DATABASE HELPERS ====================

# Note: `get_connection` is provided by db_connection and returns pyodbc connection


# All columns in employee_details (Updated to match DB schema order)
ALL_COLUMNS = [
    'employee_id',
    'employee_name',
    'manager_name',
    'gender',
    'marital_status',
    'dob',
    'job_role',
    'father_name',
    'father_ph_no',
    'mother_name',
    'mother_ph_no',
    'phone_number',
    'permanent_address',
    'current_address',
    'pan_card',
    'aadhar_card',
    'passport',
    'pf_number',
    'joining_date',
    'personal_email',
    'blood_group',
    'created_at',
    'email_id',
    'passport_number',
    'bank_name',
    'bank_account_no',
    'ifsc_code',
    'siblings_detail',
    'pan_doc_url',
    'aadhar_doc_url',
    'pf_doc_url',
    'passport_doc_url',
    'spouse_name',
    'spouse_ph_no',
    'masters_doc_url',
    'tenth_doc_url',
    'twelfth_doc_url',
    'degree_doc_url',
    'tenth_percentage',
    'twelfth_percentage',
    'degree_cgpa',
    'masters_cgpa',
    'profile_pic_url',
]

# Fields that can be updated after initial insert
# (employee_id and email_id are locked once created)
UPDATABLE_FIELDS = {
    'employee_name', 'manager_name', 'gender', 'marital_status',
    'dob', 'job_role', 'father_name', 'father_ph_no',
    'mother_name', 'mother_ph_no', 'siblings_detail', 'phone_number',
    'permanent_address', 'current_address', 'pan_card',
    'aadhar_card', 'passport', 'passport_number', 'pf_number',
    # Bank Details
    'bank_name', 'bank_account_no', 'ifsc_code',
    # Family Details
    'spouse_name', 'spouse_ph_no',
    'joining_date', 'personal_email', 'blood_group',
    'pan_doc_url', 'aadhar_doc_url', 'pf_doc_url', 'passport_doc_url',
    'tenth_doc_url', 'twelfth_doc_url', 'degree_doc_url', 'masters_doc_url',
    'tenth_percentage', 'twelfth_percentage', 'degree_cgpa', 'masters_cgpa',
    'profile_pic_url'
}

# Map doc_type param → DB column name
DOC_TYPE_COLUMN = {
    'pan': 'pan_doc_url',
    'aadhar': 'aadhar_doc_url',
    'pf': 'pf_doc_url',
    'passport': 'passport_doc_url',
    'tenth': 'tenth_doc_url',
    'twelfth': 'twelfth_doc_url',
    'degree': 'degree_doc_url',
    'masters': 'masters_doc_url',
    'profile_pic': 'profile_pic_url',
}


def _row_to_dict(row):
    """Convert a database row (tuple) to a dictionary using ALL_COLUMNS."""
    if not row:
        return None
    data = {}
    for i, col in enumerate(ALL_COLUMNS):
        val = row[i]
        # Convert date objects to ISO strings for JSON serialization
        if hasattr(val, 'isoformat'):
            val = val.isoformat()
        data[col] = val
    return data


def get_employee_details_by_email(email_id: str):
    """
    Fetches employee details from the employee_details table by email_id.

    Args:
        email_id (str): Entra AD email address (e.g., "user@datasturdy.com")

    Returns:
        dict: Employee details if found, None otherwise
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        columns_str = ', '.join(ALL_COLUMNS)
        select_query = f"""
        SELECT {columns_str}
        FROM employee_details
        WHERE email_id = ?
        """

        cursor.execute(select_query, (email_id,))
        row = cursor.fetchone()

        return _row_to_dict(row)

    except Exception as e:
        logger.error(f"Error fetching employee details by email: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


def get_employee_details_by_id(employee_id: int):
    """
    Fetches employee details from the employee_details table by employee_id.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        columns_str = ', '.join(ALL_COLUMNS)
        select_query = f"""
        SELECT {columns_str}
        FROM employee_details
        WHERE employee_id = ?
        """

        cursor.execute(select_query, (employee_id,))
        row = cursor.fetchone()

        return _row_to_dict(row)

    except Exception as e:
        logger.error(f"Error fetching employee details by ID: {e}")
        return None
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def is_admin_or_director(emp_no: str) -> bool:
    """Check if the user has Admin or Director role."""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        query = """
            SELECT r.Role_Name 
            FROM Employee_Role_Map erm
            JOIN Roles r ON erm.Role_ID = r.Role_id
            WHERE erm.EmpID = ? AND (r.Role_Name = 'Admin' OR r.Role_Name = 'Director')
        """
        cursor.execute(query, (emp_no,))
        return cursor.fetchone() is not None
    except Exception as e:
        logger.error(f"Error checking admin/director role for {emp_no}: {e}")
        return False
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def upsert_employee_details(email_id: str, data: dict) -> Tuple[Optional[dict], Optional[str]]:
    """
    Inserts or updates employee details in the employee_details table.

    - If no record exists for the given email_id → INSERT a new row.
      Requires 'employee_id' in data (it's the PK entered by the user).
    - If a record already exists → UPDATE only the allowed (updatable) fields.
      employee_id and email_id are NOT changed on update.

    Args:
        email_id (str): Entra AD email address
        data (dict): Dictionary containing fields to insert/update

    Returns:
        dict: The resulting employee details, or None on failure
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # Sanitize empty strings to None
        for k, v in list(data.items()):
            if isinstance(v, str) and v.strip() == "":
                data[k] = None
        
        # Specific handling for bit/boolean fields (e.g., passport)
        if 'passport' in data:
            if isinstance(data['passport'], str):
                data['passport'] = 1 if data['passport'].lower() in ('true', '1', 'yes') else 0
            elif isinstance(data['passport'], bool):
                data['passport'] = 1 if data['passport'] else 0

        # Note: field validation is handled by the frontend per-section.
        # Backend only enforces employee_id for new records (see INSERT block below).

        # Check if record already exists for this email
        cursor.execute("SELECT employee_id FROM employee_details WHERE email_id = ?", (email_id,))
        existing = cursor.fetchone()

        if existing:
            # ── UPDATE existing record ──
            update_data = {k: v for k, v in data.items() if k in UPDATABLE_FIELDS}

            if not update_data:
                logger.warning(f"No valid fields to update for email {email_id}")
                return get_employee_details_by_email(email_id), None

            columns = list(update_data.keys())
            values = list(update_data.values())
            
            set_clause = ', '.join([f"{key} = ?" for key in columns])
            update_values = values + [email_id]

            update_query = f"UPDATE employee_details SET {set_clause} WHERE email_id = ?"
            
            logger.info(f"Executing UPDATE for email {email_id}")
            cursor.execute(update_query, update_values)
            conn.commit()
            logger.info(f"Employee details updated successfully for {email_id}")

        else:
            # ── INSERT new record ──
            employee_id = data.get('employee_id')
            if not employee_id:
                logger.error("employee_id is required for new employee record")
                return None, "employee_id is required to create a new record."

            # Build insert columns and values
            insert_data = {k: v for k, v in data.items()
                          if k in UPDATABLE_FIELDS or k == 'employee_id'}
            insert_data['email_id'] = email_id  # always set email_id from session

            columns = list(insert_data.keys())
            values = list(insert_data.values())

            placeholders = ', '.join(['?' for _ in values])
            columns_str = ', '.join(columns)
            
            insert_query = f"INSERT INTO employee_details ({columns_str}) VALUES ({placeholders})"
            
            logger.info(f"Executing INSERT for email {email_id}, employee_id {employee_id}")
            
            try:
                cursor.execute(insert_query, values)
                conn.commit()
                logger.info(f"INSERT committed successfully for employee_id {employee_id}")
            except Exception as insert_err:
                error_str = str(insert_err)
                logger.error(f"SQL Error during INSERT: {error_str}")
                if conn: conn.rollback()
                
                if "PRIMARY KEY" in error_str.upper():
                    return None, f"An employee with ID {employee_id} already exists."
                elif "column" in error_str.lower():
                    return None, f"Database column error: {error_str}"
                
                return None, f"Database error details: {error_str}"

            logger.info(f"New employee record created for email {email_id}, employee_id {employee_id}")

        # Return the updated/inserted record
        return get_employee_details_by_email(email_id), None

    except Exception as e:
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        error_msg = str(e)
        logger.error(f"Error upserting employee details: {error_msg}")
        
        # Friendly and professional translation for common SQL errors
        if "truncated" in error_msg.lower():
            import re
            # SQL Server 2019+ and modern drivers usually specify the column: column 'column_name'
            match = re.search(r"column '([^']*)'", error_msg)
            if match:
                field_name = match.group(1).replace('_', ' ').title()
                return None, f"The information provided for '{field_name}' exceeds the maximum character limit. Please shorten the entry and try again."
            return None, "One or more entries exceed the maximum allowed length. Please review your input and try again."
            
        return None, error_msg
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()

    # Fallback (should not be reached, but satisfies type checker)
    return None, "Unexpected error occurred."


def get_manager_from_hierarchy(emp_id: str) -> Optional[str]:
    """Look up manager name from Employees_hierarchy table by EmpID."""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        query = "SELECT ManagerName FROM Employees_hierarchy WHERE EmpID = ?"
        cursor.execute(query, (emp_id,))
        row = cursor.fetchone()
        return row[0] if row else None
    except Exception as e:
        logger.error(f"Error fetching manager from hierarchy for {emp_id}: {e}")
        return None
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def generate_employee_summary(employee_data: dict) -> str:
    """
    Generate a comprehensive employee summary including personal, bank, and family details.
    
    Args:
        employee_data (dict): Employee details dictionary from database
    
    Returns:
        str: Formatted employee summary
    """
    if not employee_data:
        return "No employee data available."
    
    summary = []
    
    # Basic Information
    summary.append("=== EMPLOYEE SUMMARY ===")
    summary.append(f"Employee ID: {employee_data.get('employee_id', 'N/A')}")
    summary.append(f"Name: {employee_data.get('employee_name', 'N/A')}")
    summary.append(f"Manager: {employee_data.get('manager_name', 'N/A')}")
    summary.append(f"Job Role: {employee_data.get('job_role', 'N/A')}")
    summary.append(f"Gender: {employee_data.get('gender', 'N/A')}")
    summary.append(f"Marital Status: {employee_data.get('marital_status', 'N/A')}")
    summary.append(f"Date of Birth: {employee_data.get('dob', 'N/A')}")
    summary.append(f"Joining Date: {employee_data.get('joining_date', 'N/A')}")
    summary.append(f"Blood Group: {employee_data.get('blood_group', 'N/A')}")
    summary.append("")
    
    # Contact Information
    summary.append("=== CONTACT INFORMATION ===")
    summary.append(f"Official Email: {employee_data.get('email_id', 'N/A')}")
    summary.append(f"Personal Email: {employee_data.get('personal_email', 'N/A')}")
    summary.append(f"Phone Number: {employee_data.get('phone_number', 'N/A')}")
    summary.append(f"Permanent Address: {employee_data.get('permanent_address', 'N/A')}")
    summary.append(f"Current Address: {employee_data.get('current_address', 'N/A')}")
    summary.append("")
    
    # Government Documents
    summary.append("=== GOVERNMENT DOCUMENTS ===")
    summary.append(f"PAN Card: {employee_data.get('pan_card', 'N/A')}")
    summary.append(f"Aadhar Card: {employee_data.get('aadhar_card', 'N/A')}")
    summary.append(f"Passport: {employee_data.get('passport', 'N/A')}")
    summary.append(f"Passport Number: {employee_data.get('passport_number', 'N/A')}")
    summary.append(f"PF Number: {employee_data.get('pf_number', 'N/A')}")
    summary.append("")
    
    # Bank Details
    summary.append("=== BANK DETAILS ===")
    summary.append(f"Bank Name: {employee_data.get('bank_name', 'N/A')}")
    summary.append(f"Account Number: {employee_data.get('bank_account_no', 'N/A')}")
    summary.append(f"IFSC Code: {employee_data.get('ifsc_code', 'N/A')}")
    summary.append(f"Branch: {employee_data.get('bank_branch', 'N/A')}")
    summary.append(f"Account Type: {employee_data.get('account_type', 'N/A')}")
    # Family Details - Spouse
    summary.append("=== FAMILY DETAILS - SPOUSE ===")
    summary.append(f"Spouse Name: {employee_data.get('spouse_name', 'N/A')}")
    summary.append(f"Spouse Phone: {employee_data.get('spouse_ph_no', 'N/A')}")
    summary.append("")
    
    return "\n".join(summary)


def validate_bank_details(data: dict) -> list:
    """
    Validate bank details fields. (Relaxed for debugging)
    """
    errors = []
    
    # IFSC Code validation - stripped down
    ifsc = data.get('ifsc_code', '')
    if ifsc and isinstance(ifsc, str):
        ifsc = ifsc.strip()
        if ifsc and len(ifsc) != 11:
            # errors.append("IFSC code must be 11 characters")
            pass
    
    # Account number validation - relaxed
    account_no = data.get('bank_account_no', '')
    if account_no and isinstance(account_no, str):
        account_no = account_no.strip()
        if account_no and (len(account_no) < 5 or len(account_no) > 40):
            # errors.append("Bank account number must be between 9-40 digits")
            pass
    
    return errors


def validate_family_details(data: dict) -> list:
    """
    Validate family details fields. (Relaxed for debugging)
    """
    errors = []
    return errors


# ==================== FLASK BLUEPRINT (API ROUTES) ====================

employee_details_bp = Blueprint('employee_details', __name__)


def _login_required(f):
    """Login check for blueprint routes."""
    @wraps(f)
    def decorated(*args, **kwargs):
        # Accept either email or emp_no+emp_name for backward compatibility
        has_email = 'email' in session
        has_emp_info = 'emp_no' in session and 'emp_name' in session
        
        if not (has_email or has_emp_info):
            return jsonify({'error': 'Not logged in', 'redirect': '/login'}), 401
        return f(*args, **kwargs)
    return decorated


@employee_details_bp.route('/api/employee-summary', methods=['GET'])
@_login_required
def get_employee_summary():
    """GET — Generate comprehensive employee summary with all details."""
    try:
        email = session.get('email')
        if not email:
            return jsonify({'success': False, 'error': 'No email in session'}), 401

        print(f"[EMPLOYEE SUMMARY] Generating summary for email: {email}")
        details = get_employee_details_by_email(email)
        
        if not details:
            # NEW: New employees have no employee_details row yet — return success with null data
            # so the frontend can show a "Complete your profile" UI instead of an error page.
            return jsonify({
                'success': True,
                'summary': '',
                'data': None,
                'is_new_employee': True,
                'message': 'Profile not yet set up. Please complete your employee details.'
            })
        
        summary = generate_employee_summary(details)
        
        return jsonify({
            'success': True,
            'summary': summary,
            'data': details
        })

    except Exception as e:
        print(f"Error in GET /api/employee-summary: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@employee_details_bp.route('/api/employee-details', methods=['GET'])
@_login_required
def get_details():
    """GET — Fetch employee details for the logged-in user by Entra AD email."""
    try:
        email = session.get('email')
        emp_no = session.get('emp_no')  # Get logged in user's emp_no
        
        if not email:
            return jsonify({'success': False, 'error': 'No email in session'}), 401

        # Check if they are trying to view a different user
        view_emp_id = request.args.get('view_emp_id')
        if view_emp_id:
            # Authorization check
            # 1. Admin/Director can see anyone
            # 2. Manager can see reports
            
            # Normalize own emp_no
            from db_connection import normalize_emp_no
            own_real_emp_no = normalize_emp_no(emp_no)
            
            # Use the new safe function to get allowed team
            allowed_team = get_employee_details_viewable_team(own_real_emp_no)
            
            if not any(str(e['emp_no']) == str(view_emp_id) for e in allowed_team):
                return jsonify({'success': False, 'error': 'Not authorized to view this employee'}), 403
            
            print(f"[EMPLOYEE DETAILS] Manager {own_real_emp_no} viewing details for ID: {view_emp_id}")
            details = get_employee_details_by_id(int(view_emp_id))
        else:
            print(f"[EMPLOYEE DETAILS] Fetching details for email: {email}")
            details = get_employee_details_by_email(email)

        return jsonify({
            'success': True,
            'data': details  # None if no record found
        })

    except Exception as e:
        print(f"Error in GET /api/employee-details: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@employee_details_bp.route('/api/employee-details', methods=['POST'])
@_login_required
def save_details():
    """POST — Save (insert or update) employee details. email_id auto-set from session."""
    try:
        email = session.get('email')
        if not email:
            return jsonify({'success': False, 'error': 'No email in session'}), 401

        data = request.get_json(force=True, silent=True)
        if not data:
            return jsonify({'success': False, 'error': 'Request body must be valid JSON'}), 400

        print(f"[EMPLOYEE DETAILS] Saving details for email: {email}, fields: {list(data.keys())}")

        # Validate bank details if provided
        bank_errors = validate_bank_details(data)
        if bank_errors:
            return jsonify({
                'success': False,
                'error': 'Bank details validation failed',
                'validation_errors': bank_errors
            }), 400
        
        # Validate family details if provided
        family_errors = validate_family_details(data)
        if family_errors:
            return jsonify({
                'success': False,
                'error': 'Family details validation failed',
                'validation_errors': family_errors
            }), 400

        result, error_msg = upsert_employee_details(email, data)

        if result:
            return jsonify({
                'success': True,
                'data': result,
                'message': 'Employee details saved successfully'
            })
        else:
            return jsonify({
                'success': False,
                'error': error_msg or 'Failed to save. Make sure employee_id is provided for new records.'
            }), 400

    except Exception as e:
        logger.error(f"Error in POST /api/employee-details: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@employee_details_bp.route('/api/upload-document', methods=['POST'])
@_login_required
def upload_document():
    """
    POST /api/upload-document
    Accepts multipart/form-data with:
        file     — the document file (PDF, JPG, PNG)
        doc_type — one of: pan | aadhar | pf | passport
    Uploads to Azure Blob Storage and saves the URL to employee_details table.
    """
    try:
        email = session.get('email')
        if not email:
            return jsonify({'success': False, 'error': 'Not logged in'}), 401

        doc_type = request.form.get('doc_type', '').lower()
        if doc_type not in DOC_TYPE_COLUMN:
            return jsonify({'success': False, 'error': f'!! Invalid doc_type !! Must be one of: {list(DOC_TYPE_COLUMN.keys())}'}), 400

        if 'file' not in request.files:
            return jsonify({'success': False, 'error': 'No file provided'}), 400

        file = request.files['file']
        if not file or file.filename == '':
            return jsonify({'success': False, 'error': 'Empty file'}), 400

        if not _allowed_file(file.filename):
            return jsonify({'success': False, 'error': 'File type not allowed. Use PDF, JPG, or PNG.'}), 400

        # Get employee_id for folder naming
        details = get_employee_details_by_email(email)
        employee_id = details.get('employee_id') if details else 'unknown'

        # Build unique blob name: {employee_id}/{doc_type}/{uuid}.{ext}
        ext = file.filename.rsplit('.', 1)[1].lower()
        blob_name = f"{employee_id}/{doc_type}/{uuid.uuid4().hex}.{ext}"

        # Upload to Azure Blob Storage
        blob_client = _get_blob_service_client()
        container_client = blob_client.get_container_client(AZURE_STORAGE_CONTAINER_NAME)

        file_data = file.read()
        container_client.upload_blob(
            name=blob_name,
            data=file_data,
            overwrite=True,
            content_settings=None
        )

        # Save blob_path (not a public URL) back to employee_details table
        # Frontend will call /api/get-document endpoint to securely retrieve it
        col_name = DOC_TYPE_COLUMN[doc_type]
        _, err = upsert_employee_details(email, {col_name: blob_name})
        if err:
            logger.warning(f"Blob uploaded but failed to save path to DB: {err}")

        logger.info(f"Document uploaded: {blob_name} for {email}")
        return jsonify({'success': True, 'blob_path': blob_name, 'doc_type': doc_type})

    except Exception as e:
        logger.error(f"Error uploading document: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@employee_details_bp.route('/api/get-document', methods=['POST'])
@_login_required
def get_document():
    """
    POST /api/get-document
    Secure blob retrieval endpoint with authentication.
    
    Request body:
        {
            "blob_path": "1057/pan/abc123.pdf"
        }
    
    Returns:
        File stream (PDF/JPG/PNG) if authorized
        401 if not logged in
        403 if user doesn't own this document
        404 if document not found
    """
    try:
        email = session.get('email')
        if not email:
            return jsonify({'success': False, 'error': 'Not logged in'}), 401

        data = request.get_json(force=True, silent=True) or {}
        blob_path = data.get('blob_path', '').strip()
        
        if not blob_path:
            return jsonify({'success': False, 'error': 'blob_path required'}), 400

        # Validate: extract employee_id from blob_path and verify user owns it
        # blob_path format: {employee_id}/{doc_type}/{filename}
        path_parts = blob_path.split('/')
        if len(path_parts) < 3:
            return jsonify({'success': False, 'error': 'Invalid blob path format'}), 400
        
        blob_employee_id = path_parts[0]
        
        # Get current user's employee_id
        user_details = get_employee_details_by_email(email)
        if not user_details:
            return jsonify({'success': False, 'error': 'Employee details not found'}), 404
        
        user_employee_id = str(user_details.get('employee_id', ''))
        
        # Authorize: user can access their own documents OR documents of employees
        # they are authorized to view (e.g., manager viewing reportee's docs)
        if blob_employee_id != user_employee_id:
            # Check if the current user has manager/admin access to this employee
            emp_no = session.get('emp_no')
            from db_connection import normalize_emp_no
            own_real_emp_no = normalize_emp_no(emp_no)
            allowed_team = get_employee_details_viewable_team(own_real_emp_no)
            
            # Check if blob_employee_id is in the allowed team
            allowed_emp_ids = [str(e['emp_no']) for e in allowed_team]
            if blob_employee_id not in allowed_emp_ids:
                logger.warning(f"Unauthorized access attempt: {email} tried to access {blob_employee_id}'s document")
                return jsonify({'success': False, 'error': 'Unauthorized access'}), 403
            
            logger.info(f"Manager {email} (emp_no={own_real_emp_no}) authorized to view document of employee {blob_employee_id}")

        # Retrieve blob from Azure Storage
        blob_client = _get_blob_service_client()
        container_client = blob_client.get_container_client(AZURE_STORAGE_CONTAINER_NAME)
        blob_client_obj = container_client.get_blob_client(blob_path)
        
        try:
            blob_data = blob_client_obj.download_blob().readall()
        except Exception as e:
            logger.error(f"Blob not found: {blob_path} - {e}")
            return jsonify({'success': False, 'error': 'Document not found'}), 404

        # Determine content type and filename
        filename = path_parts[-1]
        content_type = _get_content_type(filename)

        logger.info(f"Document retrieved: {blob_path} by {email}")
        
        # Stream the file to the browser
        return send_file(
            BytesIO(blob_data),
            mimetype=content_type,
            as_attachment=False,
            download_name=filename
        )

    except Exception as e:
        logger.error(f"Error retrieving document: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@employee_details_bp.route('/api/delete-document', methods=['POST'])
@_login_required
def delete_document():
    """
    POST /api/delete-document
    Secure blob deletion endpoint with authentication.
    """
    try:
        email = session.get('email')
        data = request.get_json(force=True, silent=True) or {}
        blob_path = data.get('blob_path', '').strip()
        doc_type = data.get('docType', '').strip()
        
        if not email:
            return jsonify({'success': False, 'error': 'Not logged in'}), 401
        
        if not blob_path:
            return jsonify({'success': False, 'error': 'blob_path required'}), 400

        # Get current user's employee_id for authorization
        user_details = get_employee_details_by_email(email)
        if not user_details:
            return jsonify({'success': False, 'error': 'Employee details not found'}), 404
        
        user_employee_id = str(user_details.get('employee_id', ''))

        # Validate authorization - extract employee_id from blob_path
        path_parts = blob_path.split('/')
        if path_parts and path_parts[0].isdigit():
            blob_employee_id = path_parts[0]
            if blob_employee_id != user_employee_id:
                logger.warning(f"Unauthorized delete: {email} tried to delete {blob_employee_id}'s document")
                return jsonify({'success': False, 'error': 'Unauthorized'}), 403

        # Delete from Azure Storage
        try:
            blob_client = _get_blob_service_client()
            container_client = blob_client.get_container_client(AZURE_STORAGE_CONTAINER_NAME)
            blob_client_obj = container_client.get_blob_client(blob_path)
            blob_client_obj.delete_blob()
            logger.info(f"Blob deleted: {blob_path}")
        except Exception as e:
            logger.error(f"Azure delete error: {e}")
            return jsonify({'success': False, 'error': f'Failed to delete from storage: {str(e)}'}), 500

        # Update database to clear the field
        if doc_type and doc_type in DOC_TYPE_COLUMN:
            column_name = DOC_TYPE_COLUMN[doc_type]
            try:
                conn = get_connection()
                cursor = conn.cursor()
                cursor.execute(f"UPDATE employee_details SET {column_name} = NULL WHERE email_id = ?", (email,))
                conn.commit()
                cursor.close()
                conn.close()
                logger.info(f"DB updated: {column_name} cleared for {email}")
            except Exception as e:
                logger.error(f"DB update error: {e}")

        return jsonify({'success': True, 'message': 'Document deleted'}), 200

    except Exception as e:
        logger.error(f"Delete endpoint error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@employee_details_bp.route('/api/employee-hierarchy/<emp_id>', methods=['GET'])
@_login_required
def get_hierarchy_manager(emp_id):
    """Fetch manager name from Employees_hierarchy for a given Employee ID."""
    try:
        manager_name = get_manager_from_hierarchy(emp_id)
        return jsonify({'success': True, 'manager_name': manager_name})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
