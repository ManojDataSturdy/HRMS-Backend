"""
Expense Claims Management Module
Handles employee expense submissions, manager approvals, and finance verification.
Uses Azure Blob Storage for receipt files and Azure SQL for data.

NOTE: The base expense_claims table schema is:
  expense_id, employee_id, amount, description, receipt_url, status,
  submitted_at, updated_at, manager_id, manager_comments, manager_actioned_at,
  finance_id, finance_comments, finance_actioned_at

  Optional columns (added by running the ALTER TABLE SQL below):
    ALTER TABLE expense_claims ADD category NVARCHAR(100) NULL;
    ALTER TABLE expense_claims ADD expense_date DATE NULL;
"""

import logging
import os
import uuid
from flask import Blueprint, request, jsonify, session, send_file
from functools import wraps
from io import BytesIO
from azure.storage.blob import BlobServiceClient

from datetime import datetime
from azure.storage.blob import BlobServiceClient

from db_connection import get_connection

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ==================== CONFIGURATION ====================

AZURE_STORAGE_CONNECTION_STRING = os.getenv('AZURE_STORAGE_CONNECTION_STRING')
AZURE_STORAGE_CONTAINER_NAME = os.getenv('AZURE_STORAGE_CONTAINER_NAME', 'employee-details')

ALLOWED_RECEIPT_EXTENSIONS = {'pdf', 'jpg', 'jpeg', 'png'}
MAX_FILE_SIZE_BYTES = 250 * 1024  # 250 KB

# Base columns always present in expense_claims
BASE_COLS = [
    'expense_id', 'employee_id', 'amount', 'description', 'receipt_url',
    'status', 'submitted_at', 'updated_at',
    'manager_id', 'manager_comments', 'manager_actioned_at',
    'finance_id', 'finance_comments', 'finance_actioned_at',
    'quarter', 'fiscal_year', 'batch_heading'
]

# Optional extra columns
OPTIONAL_COLS = ['category_id', 'expense_date']

# ==================== DATE LOGIC ====================

def get_indian_fy_quarter(date_obj: datetime):
    """
    Returns (quarter, fiscal_year) for a given date in the Indian Financial Year context.
    Fy runs Apr 1 - Mar 31.
    Apr-Jun = Q1
    Jul-Sep = Q2
    Oct-Dec = Q3
    Jan-Mar = Q4
    If date is Jan-Mar 2024, it falls in FY 2023.
    If date is Apr-Dec 2024, it falls in FY 2024.
    """
    month = date_obj.month
    year = date_obj.year
    
    if 4 <= month <= 6:
        return 1, year
    elif 7 <= month <= 9:
        return 2, year
    elif 10 <= month <= 12:
        return 3, year
    else:
        return 4, year - 1


def _get_table_columns():
    """Gets the actual column names of expense_claims table from the DB."""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 'expense_claims'")
        cols = {r[0].lower() for r in cursor.fetchall()}
        return cols
    except Exception as e:
        logger.error(f"[EXPENSES] Could not detect columns: {e}")
        return set(c.lower() for c in BASE_COLS)
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def _build_select_cols():
    """Returns SELECT columns string and matching list based on available DB columns."""
    available = _get_table_columns()
    cols = list(BASE_COLS)
    if 'category_id' in available:
        cols.append('category_id')
    if 'expense_date' in available:
        cols.append('expense_date')
    return ', '.join(cols), cols


# ==================== HELPERS ====================

def _get_blob_service_client():
    if not AZURE_STORAGE_CONNECTION_STRING:
        raise ValueError("AZURE_STORAGE_CONNECTION_STRING not set in .env")
    return BlobServiceClient.from_connection_string(AZURE_STORAGE_CONNECTION_STRING)


def _allowed_file(filename: str) -> bool:
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_RECEIPT_EXTENSIONS


def _get_content_type(filename: str) -> str:
    ext = filename.rsplit('.', 1)[1].lower() if '.' in filename else 'pdf'
    return {
        'pdf': 'application/pdf',
        'jpg': 'image/jpeg',
        'jpeg': 'image/jpeg',
        'png': 'image/png',
    }.get(ext, 'application/octet-stream')


def fmtAmt(amount: float) -> str:
    """Format amount as Indian Rupees."""
    return f"₹{amount:,.2f}"


def _row_to_claim(row, columns: list) -> dict:
    """Convert a DB row to a claim dict using the provided column list."""
    data = {}
    for i, col in enumerate(columns):
        val = row[i]
        if hasattr(val, 'isoformat'):
            val = val.isoformat()
        data[col] = val
    # Ensure optional fields always present with defaults
    data.setdefault('category', 'Other')
    data.setdefault('expense_date', None)
    return data


def _get_manager_team(manager_emp_no: str) -> list:
    """Returns list of employee_ids that report to this manager."""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT EmpID FROM Employees_hierarchy WHERE ManagerID = ?",
            (manager_emp_no,)
        )
        rows = cursor.fetchall()
        return [str(r[0]) for r in rows]
    except Exception as e:
        logger.error(f"Error fetching manager team: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def _get_user_role(emp_no: str) -> list:
    """Returns list of role names for the given emp_no."""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """SELECT r.Role_Name FROM Employee_Role_Map erm
               JOIN Roles r ON erm.Role_ID = r.Role_id
               WHERE erm.EmpID = ?""",
            (emp_no,)
        )
        rows = cursor.fetchall()
        return [r[0] for r in rows]
    except Exception as e:
        logger.error(f"Error fetching roles for {emp_no}: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def _get_manager_id_from_hierarchy(emp_no: str):
    """Returns the ManagerID for a given employee from Employees_hierarchy."""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT ManagerID FROM Employees_hierarchy WHERE EmpID = ?", (emp_no,))
        row = cursor.fetchone()
        return str(row[0]) if row and row[0] else None
    except Exception as e:
        logger.error(f"Error fetching manager ID for {emp_no}: {e}")
        return None
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


# ==================== BLUEPRINT ====================

expenses_bp = Blueprint('expenses', __name__)


def _login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'emp_no' not in session:
            return jsonify({'error': 'Not logged in', 'redirect': '/login'}), 401
        return f(*args, **kwargs)
    return decorated


# ==================== ROUTES ====================

@expenses_bp.route('/api/expenses/config', methods=['GET'])
@_login_required
def get_expense_config():
    """
    GET /api/expenses/config
    Returns active expense categories for the employee and calculates the remaining limits
    for the requested Indian Fiscal Year Quarter (based on ?date= param or today's date).
    Also returns office_categories for Finance users.
    """
    emp_no = session.get('emp_no')
    
    date_str = request.args.get('date')
    if date_str:
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d')
        except ValueError:
            target_date = datetime.now()
    else:
        target_date = datetime.now()
        
    target_q, target_fy = get_indian_fy_quarter(target_date)

    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # 1. Fetch employee categories
        cursor.execute(
            "SELECT category_id, category_name, quarterly_limit, requires_description "
            "FROM expense_categories "
            "WHERE is_employee_expense = 1 AND is_active = 1"
        )
        categories = []
        for row in cursor.fetchall():
            cat = {
                'id': row[0],
                'name': row[1],
                'base_limit': float(row[2]) if row[2] is not None else None,
                'requires_description': bool(row[3])
            }
            categories.append(cat)
            
        # 1b. Fetch office categories for Finance users
        cursor.execute(
            "SELECT category_id, category_name, requires_description "
            "FROM expense_categories "
            "WHERE is_employee_expense = 0 AND is_active = 1"
        )
        office_categories = []
        for row in cursor.fetchall():
            cat = {
                'id': row[0],
                'name': row[1],
                'requires_description': bool(row[2])
            }
            office_categories.append(cat)

        # 2. Handle dynamic limits (e.g. Award limit is based on family size)
        for cat in categories:
            if cat['name'] == 'Award' and cat['base_limit']:
                cursor.execute(
                    "SELECT father_name, mother_name, spouse_name, siblings_detail "
                    "FROM employee_details WHERE employee_id = ?", (emp_no,)
                )
                emp_details = cursor.fetchone()
                if emp_details:
                    family_count = 0
                    if emp_details[0]: family_count += 1 # Father
                    if emp_details[1]: family_count += 1 # Mother
                    if emp_details[2]: family_count += 1 # Spouse
                    if emp_details[3]:
                        try:
                            # Naive sibling extraction (summing numbers in string "1 Brother 1 Sister")
                            nums = [int(s) for s in emp_details[3].split() if s.isdigit()]
                            family_count += sum(nums) if nums else 1 # Default 1 if text is entered without digits
                        except:
                            family_count += 1
                            
                    cat['dynamic_limit'] = cat['base_limit'] * family_count
                else:
                    cat['dynamic_limit'] = cat['base_limit'] * 1 # Baseline

        # 3. Calculate spent amount in target Q for each category
        cursor.execute(
            """
            SELECT category_id, SUM(amount) 
            FROM expense_claims 
            WHERE employee_id = ? AND quarter = ? AND fiscal_year = ? 
              AND status IN ('Pending Manager', 'Approved by Manager', 'Pending Finance', 'Paid')
            GROUP BY category_id
            """, (emp_no, target_q, target_fy)
        )
        spent_map = {row[0]: float(row[1]) for row in cursor.fetchall()}

        # 4. Assemble the response
        response_categories = []
        for cat in categories:
            limit = cat.get('dynamic_limit', cat['base_limit'])
            spent = spent_map.get(cat['id'], 0.0)
            remaining = (limit - spent) if limit is not None else None
            
            # Prevent negative remaining limits (if they somehow over-submitted)
            if remaining is not None and remaining < 0:
                remaining = 0.0
                
            response_categories.append({
                'id': cat['id'],
                'name': cat['name'],
                'requires_description': cat['requires_description'],
                'limit': limit,
                'spent_this_quarter': spent,
                'remaining': remaining
            })
            
        return jsonify({
            'success': True, 
            'current_period': {'quarter': f"Q{target_q}", 'fiscal_year': f"FY{target_fy}"},
            'categories': response_categories,
            'office_categories': office_categories
        })
    except Exception as e:
        logger.error(f"Error in config route: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


@expenses_bp.route('/api/expenses/upload-receipt', methods=['POST'])
@_login_required
def upload_receipt():
    """
    POST /api/expenses/upload-receipt
    Accepts multipart/form-data:
        file            — receipt image/PDF (required)
        category_name   — e.g. 'Phone', 'WiFi' (optional, default 'misc')
        expense_date    — YYYY-MM-DD (optional, defaults to today)
    Returns: { success, blob_url }
    Blob path: {emp_no}/expenses_Q{q}_{fy}/{category_name}_bills/{uuid}.{ext}
    """
    try:
        emp_no = session.get('emp_no')

        file = request.files.get('file')
        if not file or file.filename == '':
            return jsonify({'success': False, 'error': 'No file provided'}), 400

        if not _allowed_file(file.filename):
            return jsonify({'success': False, 'error': 'Invalid file type. Use PDF, JPG, or PNG.'}), 400

        file_data = file.read()
        if len(file_data) > MAX_FILE_SIZE_BYTES:
            return jsonify({'success': False, 'error': 'File exceeds 250 KB limit'}), 400

        # Build the structured blob path
        raw_category = request.form.get('category_name', 'misc')
        category_slug = raw_category.lower().replace(' ', '_').replace('-', '_')

        expense_date_str = request.form.get('expense_date', datetime.now().strftime('%Y-%m-%d'))
        try:
            expense_date_obj = datetime.strptime(expense_date_str, '%Y-%m-%d')
        except ValueError:
            expense_date_obj = datetime.now()

        q, fy = get_indian_fy_quarter(expense_date_obj)
        ext = file.filename.rsplit('.', 1)[1].lower()
        blob_name = f"{emp_no}/expense/expense_Q{q}_{fy}/{category_slug}_bills/{uuid.uuid4().hex}.{ext}"

        logger.info(f"[EXPENSES] Uploading receipt to: {blob_name}")
        blob_svc = _get_blob_service_client()
        container = blob_svc.get_container_client(AZURE_STORAGE_CONTAINER_NAME)
        container.upload_blob(name=blob_name, data=file_data, overwrite=True)
        logger.info(f"[EXPENSES] Receipt uploaded successfully: {blob_name}")

        return jsonify({'success': True, 'blob_url': blob_name})

    except Exception as e:
        logger.error(f"[EXPENSES] upload_receipt error: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/submit', methods=['POST'])
@_login_required
def submit_expense():
    """
    POST /api/expenses/submit
    Accepts multipart/form-data:
        file            — receipt image/PDF (required)
        amount          — decimal (required)
        description     — text (optional unless requires_description is True)
        category_id     — int (required)
        expense_date    — YYYY-MM-DD (required)
    """
    try:
        emp_no = session.get('emp_no')
        
        # Log all form data and files for debugging
        logger.info(f"[EXPENSES] Submit request from {emp_no}")
        logger.info(f"[EXPENSES] Form keys: {list(request.form.keys())}")
        logger.info(f"[EXPENSES] File keys: {list(request.files.keys())}")

        # --- Multi-Expense Processing ---
        # Check if we have num_expenses field (new format)
        num_expenses_str = request.form.get('num_expenses')
        if num_expenses_str:
            num_expenses = int(num_expenses_str)
            logger.info(f"[EXPENSES] Processing {num_expenses} expenses")
        else:
            # Fallback: count amount fields
            amounts = request.form.getlist('amount')
            if not amounts:
                logger.error("[EXPENSES] No expenses submitted - no amount fields found")
                return jsonify({'success': False, 'error': 'No expenses submitted'}), 400
            num_expenses = len(amounts)
            logger.info(f"[EXPENSES] Fallback: Processing {num_expenses} expenses from amount list")

        # --- Verify Category and Limits (Pre-flight checks) ---
        conn = get_connection()
        cursor = conn.cursor()
        
        try:
            # 1. First, fetch Manager ID for the user
            manager_id = _get_manager_id_from_hierarchy(emp_no)
            
            # 2. Generate batch heading for this submission
            batch_heading = request.form.get('batch_heading', f"Q{get_indian_fy_quarter(datetime.now())[0]} Quarterly Reimbursement").strip()
            
            # 3. Iterate through and process each expense
            new_expense_ids = []
            
            # Track processed expenses for limit validation
            processed_expenses = []
            
            for i in range(num_expenses):
                # Get form data with indexed keys (e.g., amount_0, amount_1)
                amount_str = request.form.get(f'amount_{i}', '').strip()
                description = request.form.get(f'description_{i}', '').strip()
                category_id_str = request.form.get(f'category_id_{i}', '').strip()
                expense_date_str = request.form.get(f'expense_date_{i}', '').strip()
                
                logger.info(f"[EXPENSES] Processing expense {i+1}/{num_expenses}: amount={amount_str}, category={category_id_str}, date={expense_date_str}")
                
                # Get pre-uploaded receipt URL (file was uploaded separately via /api/expenses/upload-receipt)
                blob_name = request.form.get(f'receipt_url_{i}', '').strip()
                if not blob_name:
                    raise ValueError(f"Receipt is required for expense #{i+1}. Please attach a receipt file.")
                logger.info(f"[EXPENSES] Using pre-uploaded receipt: {blob_name}")

                # Validation
                try:
                    amount = float(amount_str)
                    if amount <= 0: raise ValueError()
                except ValueError:
                    raise ValueError(f"Amount must be a positive number for expense #{i+1}")
                
                try:
                    category_id = int(category_id_str)
                except ValueError:
                    raise ValueError(f"Invalid category ID for expense #{i+1}")
                
                try:
                    expense_date_obj = datetime.strptime(expense_date_str, '%Y-%m-%d')
                    submit_q, submit_fy = get_indian_fy_quarter(expense_date_obj)
                    current_q, current_fy = get_indian_fy_quarter(datetime.now())
                    if submit_fy != current_fy:
                        raise ValueError(f"Expense date must be within the current Financial Year (FY {current_fy} - Apr {current_fy-1} to Mar {current_fy})")
                except ValueError:
                    raise ValueError(f"Invalid date format for expense #{i+1}")
                
                # Check category exists and get details
                cursor.execute("SELECT category_name, quarterly_limit, requires_description FROM expense_categories WHERE category_id = ?", (category_id,))
                cat_row = cursor.fetchone()
                if not cat_row:
                    raise ValueError(f"Invalid category selected for expense #{i+1}")
                
                cat_name, base_limit, req_desc = cat_row[0], cat_row[1] if cat_row[1] is not None else None, bool(cat_row[2])
                
                if req_desc and not description:
                    raise ValueError(f"A description is required for {cat_name} (expense #{i+1})")

                # Dynamic limit logic for Awards
                limit = float(base_limit) if base_limit is not None else None
                if cat_name == 'Award' and limit:
                    cursor.execute(
                        "SELECT father_name, mother_name, spouse_name, siblings_detail FROM employee_details WHERE employee_id = ?", (emp_no,)
                    )
                    emp_details = cursor.fetchone()
                    if emp_details:
                        family_count = 0
                        if emp_details[0]: family_count += 1
                        if emp_details[1]: family_count += 1
                        if emp_details[2]: family_count += 1
                        if emp_details[3]:
                            try:
                                nums = [int(s) for s in emp_details[3].split() if s.isdigit()]
                                family_count += sum(nums) if nums else 1
                            except:
                                family_count += 1
                        limit = limit * family_count

                # Verify Remaining Limit Database
                if limit is not None:
                    cursor.execute(
                        """
                        SELECT SUM(amount) FROM expense_claims 
                        WHERE employee_id = ? AND category_id = ? AND quarter = ? AND fiscal_year = ? 
                          AND status IN ('Pending Manager', 'Approved by Manager', 'Pending Finance', 'Paid')
                        """, (emp_no, category_id, submit_q, submit_fy)
                    )
                    spent_db = cursor.fetchone()[0]
                    spent = float(spent_db) if spent_db else 0.0
                    
                    # Add amounts from previously processed expenses in this batch
                    for prev_exp in processed_expenses:
                        if prev_exp['category_id'] == category_id and prev_exp['quarter'] == submit_q and prev_exp['fiscal_year'] == submit_fy:
                            spent += prev_exp['amount']

                    if (spent + amount) > limit:
                        remaining = max(0, limit - spent)
                        raise ValueError(f"Amount for {cat_name} exceeds remaining limit. You have {fmtAmt(remaining)} left.")
                
                # Store for batch limit validation
                processed_expenses.append({
                    'category_id': category_id,
                    'amount': amount,
                    'quarter': submit_q,
                    'fiscal_year': submit_fy
                })

                
                # Database Insert
                insert_cols = ['employee_id', 'amount', 'description', 'receipt_url', 'status', 'quarter', 'fiscal_year', 'category_id', 'expense_date', 'manager_id', 'batch_heading']
                insert_vals = [emp_no, amount, description, blob_name, 'Pending Manager', submit_q, submit_fy, category_id, expense_date_str, manager_id, batch_heading]

                placeholders = ', '.join(['?' for _ in insert_vals])
                col_str = ', '.join(insert_cols)
                cursor.execute(
                    f"INSERT INTO expense_claims ({col_str}, submitted_at, updated_at) "
                    f"VALUES ({placeholders}, GETDATE(), GETDATE())",
                    insert_vals
                )
                
                # Fetch generated ID
                cursor.execute("SELECT @@IDENTITY")
                new_id = cursor.fetchone()[0]
                new_expense_ids.append(new_id)

            # --- Commit Transaction ---
            conn.commit()
            logger.info(f"[EXPENSES] {len(new_expense_ids)} claims submitted by {emp_no}")
            return jsonify({'success': True, 'expense_ids': [int(id) for id in new_expense_ids], 'message': 'Expense claims submitted successfully'})

        except Exception as ve:
            conn.rollback()
            logger.error(f"[EXPENSES] Validation/Processing error: {str(ve)}")
            logger.error(f"[EXPENSES] Error type: {type(ve).__name__}")
            import traceback
            logger.error(f"[EXPENSES] Traceback: {traceback.format_exc()}")
            return jsonify({'success': False, 'error': str(ve)}), 400
        finally:
            cursor.close()
            conn.close()

    except Exception as e:
        logger.error(f"[EXPENSES] Outer exception in POST /api/expenses/submit: {e}")
        logger.error(f"[EXPENSES] Error type: {type(e).__name__}")
        import traceback
        logger.error(f"[EXPENSES] Traceback: {traceback.format_exc()}")
        return jsonify({'success': False, 'error': f'Server error: {str(e)}'}), 500

@expenses_bp.route('/api/expenses/my-claims', methods=['GET'])
@_login_required
def my_claims():
    """GET /api/expenses/my-claims — returns claims for the logged-in employee with manager names and pending days."""
    try:
        emp_no = session.get('emp_no')
        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT ec.*, cat.category_name, e.EmpName as manager_name,
                       DATEDIFF(day, ec.submitted_at, GETDATE()) as days_pending
                FROM expense_claims ec
                LEFT JOIN expense_categories cat ON ec.category_id = cat.category_id
                LEFT JOIN Employees_hierarchy e ON ec.manager_id = e.EmpID
                WHERE ec.employee_id = ? 
                ORDER BY ec.submitted_at DESC
                """,
                (emp_no,)
            )
            rows = cursor.fetchall()
            columns = [column[0] for column in cursor.description]
            claims = [dict(zip(columns, row)) for row in rows]
            
            # Format dates to ISO strings for frontend
            for claim in claims:
                for k, v in claim.items():
                    if hasattr(v, 'isoformat'):
                        claim[k] = v.isoformat()
                        
            return jsonify({'success': True, 'claims': claims})
        finally:
            cursor.close()
            conn.close()
    except Exception as e:
        logger.error(f"Error in GET /api/expenses/my-claims: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/team-claims', methods=['GET'])
@_login_required
def team_claims():
    """GET /api/expenses/team-claims — manager sees ALL claims from their team (pending, approved, rejected, paid)."""
    try:
        emp_no = session.get('emp_no')
        team_ids = _get_manager_team(emp_no)
        roles = _get_user_role(emp_no)
        is_privileged = any(r in roles for r in ['Admin', 'Director', 'Finance', 'Manager'])

        if not team_ids and not is_privileged:
            return jsonify({'success': True, 'claims': [], 'message': 'No team members found'})

        select_str, col_list = _build_select_cols()
        conn = get_connection()
        cursor = conn.cursor()
        try:
            if is_privileged and not team_ids:
                cursor.execute(
                    """
                    SELECT ec.*, cat.category_name, eh.EmpName as employee_name
                    FROM expense_claims ec
                    LEFT JOIN expense_categories cat ON ec.category_id = cat.category_id
                    LEFT JOIN Employees_hierarchy eh ON ec.employee_id = eh.EmpID
                    ORDER BY ec.submitted_at DESC
                    """
                )
            else:
                placeholders = ', '.join(['?' for _ in team_ids])
                cursor.execute(
                    f"""
                    SELECT ec.*, cat.category_name, eh.EmpName as employee_name
                    FROM expense_claims ec
                    LEFT JOIN expense_categories cat ON ec.category_id = cat.category_id
                    LEFT JOIN Employees_hierarchy eh ON ec.employee_id = eh.EmpID
                    WHERE ec.employee_id IN ({placeholders})
                    ORDER BY ec.submitted_at DESC
                    """,
                    team_ids
                )
            rows = cursor.fetchall()
            columns = [column[0] for column in cursor.description]
            claims = [dict(zip(columns, row)) for row in rows]
            for claim in claims:
                for k, v in claim.items():
                    if hasattr(v, 'isoformat'):
                        claim[k] = v.isoformat()

            return jsonify({'success': True, 'claims': claims})
        finally:
            cursor.close()
            conn.close()

    except Exception as e:
        logger.error(f"Error in GET /api/expenses/team-claims: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500



@expenses_bp.route('/api/expenses/all-claims', methods=['GET'])
@_login_required
def all_claims():
    """GET /api/expenses/all-claims — Admin: returns all claims from all employees."""
    try:
        emp_no = session.get('emp_no')
        roles = _get_user_role(emp_no)
        if 'Admin' not in roles:
            return jsonify({'success': False, 'error': 'Unauthorized'}), 403

        conn = get_connection()
        cursor = conn.cursor()
        try:
            status_filter = request.args.get('status', '')
            if status_filter:
                cursor.execute(
                    """
                    SELECT ec.*, cat.category_name, eh.EmpName as employee_name
                    FROM expense_claims ec
                    LEFT JOIN expense_categories cat ON ec.category_id = cat.category_id
                    LEFT JOIN Employees_hierarchy eh ON ec.employee_id = eh.EmpID
                    WHERE ec.status = ?
                    ORDER BY ec.submitted_at DESC
                    """,
                    (status_filter,)
                )
            else:
                cursor.execute(
                    """
                    SELECT ec.*, cat.category_name, eh.EmpName as employee_name
                    FROM expense_claims ec
                    LEFT JOIN expense_categories cat ON ec.category_id = cat.category_id
                    LEFT JOIN Employees_hierarchy eh ON ec.employee_id = eh.EmpID
                    ORDER BY ec.submitted_at DESC
                    """
                )
            rows = cursor.fetchall()
            columns = [column[0] for column in cursor.description]
            claims = [dict(zip(columns, row)) for row in rows]
            for claim in claims:
                for k, v in claim.items():
                    if hasattr(v, 'isoformat'):
                        claim[k] = v.isoformat()
            return jsonify({'success': True, 'claims': claims})
        finally:
            cursor.close()
            conn.close()
    except Exception as e:
        logger.error(f"Error in GET /api/expenses/all-claims: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/categories', methods=['GET'])
@_login_required
def get_categories():
    """GET /api/expenses/categories — Get all categories (Admins see all, others see active)."""
    try:
        emp_no = session.get('emp_no')
        roles = _get_user_role(emp_no)
        is_admin = 'Admin' in roles
        
        conn = get_connection()
        cursor = conn.cursor()
        
        # We assume active flag might be added later, currently we just return all
        cursor.execute("SELECT category_id, category_name, requires_description, quarterly_limit FROM expense_categories")
        rows = cursor.fetchall()
        
        cats = [
            {
                'id': row[0],
                'name': row[1],
                'requires_description': bool(row[2]),
                'limit': float(row[3]) if row[3] is not None else None
            }
            for row in rows
        ]
        return jsonify({'success': True, 'categories': cats})
    except Exception as e:
        logger.error(f"Error in GET categories: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/categories', methods=['POST'])
@_login_required
def add_category():
    """POST /api/expenses/categories — Admin limits."""
    try:
        emp_no = session.get('emp_no')
        roles = _get_user_role(emp_no)
        if 'Admin' not in roles:
            return jsonify({'success': False, 'error': 'Unauthorized'}), 403
            
        data = request.json
        name = data.get('name')
        req_desc = 1 if data.get('requires_description') else 0
        limit = data.get('limit')
        if limit == '': limit = None
        
        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "INSERT INTO expense_categories (category_name, requires_description, quarterly_limit) VALUES (?, ?, ?)",
                (name, req_desc, limit)
            )
            conn.commit()
            return jsonify({'success': True, 'message': 'Category added'})
        finally:
            cursor.close()
            conn.close()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/categories/<int:cat_id>', methods=['PUT'])
@_login_required
def update_category(cat_id):
    try:
        emp_no = session.get('emp_no')
        roles = _get_user_role(emp_no)
        if 'Admin' not in roles:
            return jsonify({'success': False, 'error': 'Unauthorized'}), 403
            
        data = request.json
        name = data.get('name')
        req_desc = 1 if data.get('requires_description') else 0
        limit = data.get('limit')
        if limit == '': limit = None
        
        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "UPDATE expense_categories SET category_name=?, requires_description=?, quarterly_limit=? WHERE category_id=?",
                (name, req_desc, limit, cat_id)
            )
            conn.commit()
            return jsonify({'success': True, 'message': 'Category updated'})
        finally:
            cursor.close()
            conn.close()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@expenses_bp.route('/api/expenses/manager-action', methods=['POST'])
@_login_required
def manager_action():
    """POST /api/expenses/manager-action — approve or reject a pending claim."""
    try:
        emp_no = session.get('emp_no')
        data = request.get_json(force=True, silent=True) or {}

        expense_id = data.get('expense_id')
        action = data.get('action', '').lower()
        comments = data.get('comments', '').strip()

        if not expense_id:
            return jsonify({'success': False, 'error': 'expense_id is required'}), 400
        if action not in ('approve', 'reject'):
            return jsonify({'success': False, 'error': 'action must be "approve" or "reject"'}), 400
        if action == 'reject' and not comments:
            return jsonify({'success': False, 'error': 'Comments are required when rejecting'}), 400

        new_status = 'Approved' if action == 'approve' else 'Rejected'

        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                """UPDATE expense_claims
                   SET status=?, manager_id=?, manager_comments=?, manager_actioned_at=GETDATE(), updated_at=GETDATE()
                   WHERE expense_id=? AND status='Pending Manager'""",
                (new_status, emp_no, comments, expense_id)
            )
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'error': 'Claim not found or already actioned'}), 404
            conn.commit()
            logger.info(f"[EXPENSES] Claim #{expense_id} {new_status} by manager {emp_no}")
            return jsonify({'success': True, 'status': new_status, 'message': f'Claim {new_status.lower()} successfully'})
        finally:
            cursor.close()
            conn.close()

    except Exception as e:
        logger.error(f"Error in POST /api/expenses/manager-action: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/finance', methods=['GET'])
@_login_required
def finance_queue():
    """GET /api/expenses/finance — returns all approved claims for finance review."""
    try:
        select_str, col_list = _build_select_cols()
        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT ec.*, cat.category_name 
                FROM expense_claims ec
                LEFT JOIN expense_categories cat ON ec.category_id = cat.category_id
                WHERE ec.status = 'Approved' 
                ORDER BY ec.manager_actioned_at ASC
                """
            )
            rows = cursor.fetchall()
            columns = [column[0] for column in cursor.description]
            claims = [dict(zip(columns, row)) for row in rows]
            for claim in claims:
                for k, v in claim.items():
                    if hasattr(v, 'isoformat'):
                        claim[k] = v.isoformat()

            return jsonify({'success': True, 'claims': claims})
        finally:
            cursor.close()
            conn.close()
    except Exception as e:
        logger.error(f"Error in GET /api/expenses/finance: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/finance-action', methods=['POST'])
@_login_required
def finance_action():
    """POST /api/expenses/finance-action — mark approved claim as Verified."""
    try:
        emp_no = session.get('emp_no')
        data = request.get_json(force=True, silent=True) or {}

        expense_id = data.get('expense_id')
        comments = data.get('comments', '').strip()

        if not expense_id:
            return jsonify({'success': False, 'error': 'expense_id is required'}), 400

        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                """UPDATE expense_claims
                   SET status='Paid', finance_id=?, finance_comments=?, finance_actioned_at=GETDATE(), updated_at=GETDATE(), paid_at=GETDATE()
                   WHERE expense_id=? AND status='Approved'""",
                (emp_no, comments, expense_id)
            )
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'error': 'Claim not found or not in Approved state'}), 404
            conn.commit()
            logger.info(f"[EXPENSES] Claim #{expense_id} verified by finance {emp_no}")
            return jsonify({'success': True, 'status': 'Paid', 'message': 'Claim marked as Paid'})
        finally:
            cursor.close()
            conn.close()

    except Exception as e:
        logger.error(f"Error in POST /api/expenses/finance-action: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/office', methods=['POST'])
@_login_required
def submit_office_expense():
    """
    POST /api/expenses/office
    Finance-only route to log internal office expenses.
    """
    try:
        emp_no = session.get('emp_no')
        roles = _get_user_role(emp_no)
        if 'Finance' not in roles:
            return jsonify({'success': False, 'error': 'Unauthorized: Finance role required'}), 403

        # Form data
        amount_str = request.form.get('amount', '').strip()
        description = request.form.get('description', '').strip()
        category_id_str = request.form.get('category_id', '').strip()
        expense_date_str = request.form.get('expense_date', '').strip()
        
        if not amount_str or not category_id_str or not expense_date_str:
            return jsonify({'success': False, 'error': 'Amount, Category, and Date are required'}), 400
            
        amount = float(amount_str)
        category_id = int(category_id_str)
        
        expense_date_obj = datetime.strptime(expense_date_str, '%Y-%m-%d')
        submit_q, submit_fy = get_indian_fy_quarter(expense_date_obj)
        current_q, current_fy = get_indian_fy_quarter(datetime.now())
        if submit_fy != current_fy:
            return jsonify({'success': False, 'error': f"Expense date must be within the current Financial Year (FY {current_fy} - Apr {current_fy-1} to Mar {current_fy})"}), 400

        blob_name = None
        if 'file' in request.files and request.files['file'].filename != '':
            file = request.files['file']
            if _allowed_file(file.filename):
                file_data = file.read()
                ext = file.filename.rsplit('.', 1)[1].lower()
                blob_name = f"office_expenses/{expense_date_obj.year}/Q{submit_q}/{uuid.uuid4().hex}.{ext}"
                blob_svc = _get_blob_service_client()
                container = blob_svc.get_container_client(AZURE_STORAGE_CONTAINER_NAME)
                container.upload_blob(name=blob_name, data=file_data, overwrite=True)

        conn = get_connection()
        cursor = conn.cursor()
        try:
            # Check req desc
            cursor.execute("SELECT category_name, requires_description FROM expense_categories WHERE category_id = ?", (category_id,))
            cat_row = cursor.fetchone()
            if not cat_row:
                return jsonify({'success': False, 'error': 'Invalid category'}), 400
                
            cat_name, req_desc = cat_row[0], bool(cat_row[1])
            if req_desc and not description:
                return jsonify({'success': False, 'error': f'Description is required for {cat_name}'}), 400

            cursor.execute(
                """INSERT INTO office_expenses 
                   (category_id, amount, description, receipt_url, expense_date, quarter, fiscal_year, submitted_by, submitted_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, GETDATE())""",
                (category_id, amount, description, blob_name, expense_date_str, submit_q, submit_fy, emp_no)
            )
            conn.commit()
            return jsonify({'success': True, 'message': 'Office expense logged successfully'})
        finally:
            cursor.close()
            conn.close()

    except Exception as e:
        logger.error(f"Error in POST /api/expenses/office: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500
        cursor = conn.cursor()
        try:
            cursor.execute(
                """UPDATE expense_claims
                   SET status='Verified', finance_id=?, finance_comments=?, finance_actioned_at=GETDATE(), updated_at=GETDATE()
                   WHERE expense_id=? AND status='Approved'""",
                (emp_no, comments, expense_id)
            )
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'error': 'Claim not found or not in Approved status'}), 404
            conn.commit()
            logger.info(f"[EXPENSES] Claim #{expense_id} Verified by finance {emp_no}")
            return jsonify({'success': True, 'status': 'Verified', 'message': 'Claim marked as verified'})
        finally:
            cursor.close()
            conn.close()

    except Exception as e:
        logger.error(f"Error in POST /api/expenses/finance-action: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@expenses_bp.route('/api/expenses/get-receipt', methods=['POST'])
@expenses_bp.route('/api/expenses/get-document', methods=['POST'])
@_login_required
def get_receipt():
    """
    POST /api/expenses/get-receipt
    Body: { blob_path: "expenses/1057/abc123.pdf" }
    Secure receipt retrieval. Owner or manager/admin only.
    """
    try:
        emp_no = session.get('emp_no')
        data = request.get_json(force=True, silent=True) or {}
        blob_path = data.get('blob_path', '').strip()

        if not blob_path:
            return jsonify({'success': False, 'error': 'blob_path is required'}), 400

        parts = blob_path.split('/')
        if len(parts) >= 2 and parts[0] == 'expenses':
            blob_owner = parts[1]
        elif len(parts) >= 2 and parts[1] == 'expense':
            blob_owner = parts[0]
        else:
            logger.warning(f"[EXPENSES] Invalid blob path format: {blob_path}")
            return jsonify({'success': False, 'error': 'Invalid blob path'}), 400

        roles = _get_user_role(emp_no)
        team = _get_manager_team(emp_no)
        is_privileged = any(r in roles for r in ['Admin', 'Director', 'Finance', 'Manager'])
        is_own = (str(blob_owner) == str(emp_no))
        is_team = (str(blob_owner) in team)

        if not (is_own or is_team or is_privileged):
            logger.warning(f"[EXPENSES] Unauthorized access: {emp_no} tried to access {blob_owner}'s receipt")
            return jsonify({'success': False, 'error': 'Unauthorized access'}), 403
        
        logger.info(f"[EXPENSES] Receipt access authorized: {emp_no} accessing {blob_owner}'s receipt")

        blob_svc = _get_blob_service_client()
        container = blob_svc.get_container_client(AZURE_STORAGE_CONTAINER_NAME)
        blob_obj = container.get_blob_client(blob_path)

        try:
            blob_data = blob_obj.download_blob().readall()
        except Exception:
            return jsonify({'success': False, 'error': 'Receipt not found'}), 404

        content_type = _get_content_type(blob_path)
        ext = blob_path.rsplit('.', 1)[1].lower()

        return send_file(
            BytesIO(blob_data),
            mimetype=content_type,
            as_attachment=False,
            download_name=f"receipt.{ext}"
        )

    except Exception as e:
        logger.error(f"Error in POST /api/expenses/get-receipt: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/user-role', methods=['GET'])
@_login_required
def get_user_expense_role():
    """GET /api/expenses/user-role — returns the user's expense-relevant roles."""
    try:
        emp_no = session.get('emp_no')
        roles = _get_user_role(emp_no)
        team = _get_manager_team(emp_no)
        return jsonify({
            'success': True,
            'roles': roles,
            'is_manager': len(team) > 0 or any(r in roles for r in ['Admin', 'Director', 'Manager']),
            'is_finance': any(r in roles for r in ['Finance', 'Admin', 'Director']),
            'team_size': len(team),
        })
    except Exception as e:
        logger.error(f"Error in GET /api/expenses/user-role: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/<int:expense_id>', methods=['PUT'])
@_login_required
def update_expense(expense_id):
    """PUT /api/expenses/<expense_id> — Update an expense claim (only if status is Pending Manager)."""
    try:
        emp_no = session.get('emp_no')
        conn = get_connection()
        cursor = conn.cursor()
        
        try:
            # Check if expense exists and belongs to user and is editable
            cursor.execute(
                "SELECT status, employee_id, receipt_url FROM expense_claims WHERE expense_id = ?",
                (expense_id,)
            )
            row = cursor.fetchone()
            
            if not row:
                return jsonify({'success': False, 'error': 'Expense not found'}), 404
            
            status, owner_id, old_receipt_url = row[0], row[1], row[2]
            
            if str(owner_id) != str(emp_no):
                return jsonify({'success': False, 'error': 'Unauthorized'}), 403
            
            if status != 'Pending Manager':
                return jsonify({'success': False, 'error': 'Cannot edit expense after manager approval'}), 400
            
            # Get form data
            amount_str = request.form.get('amount', '').strip()
            description = request.form.get('description', '').strip()
            category_id_str = request.form.get('category_id', '').strip()
            expense_date_str = request.form.get('expense_date', '').strip()
            
            if not all([amount_str, category_id_str, expense_date_str]):
                return jsonify({'success': False, 'error': 'Missing required fields'}), 400
            
            amount = float(amount_str)
            category_id = int(category_id_str)
            expense_date_obj = datetime.strptime(expense_date_str, '%Y-%m-%d')
            submit_q, submit_fy = get_indian_fy_quarter(expense_date_obj)
            
            # Check if new file is uploaded
            receipt_url = old_receipt_url
            if 'file' in request.files and request.files['file'].filename:
                file = request.files['file']
                if not _allowed_file(file.filename):
                    return jsonify({'success': False, 'error': 'Invalid file type'}), 400
                
                file_data = file.read()
                if len(file_data) > MAX_FILE_SIZE_BYTES:
                    return jsonify({'success': False, 'error': 'File exceeds 250 KB limit'}), 400
                
                # Upload new receipt
                blob_svc = _get_blob_service_client()
                container = blob_svc.get_container_client(AZURE_STORAGE_CONTAINER_NAME)
                ext = file.filename.rsplit('.', 1)[1].lower()
                receipt_url = f"{emp_no}/expense/expense_Q{submit_q}_{submit_fy}/updated/{uuid.uuid4().hex}.{ext}"
                container.upload_blob(name=receipt_url, data=file_data, overwrite=True)
                
                # Delete old receipt
                if old_receipt_url:
                    try:
                        old_blob = container.get_blob_client(old_receipt_url)
                        old_blob.delete_blob()
                    except:
                        pass  # Ignore if old blob doesn't exist
            
            # Update database
            cursor.execute(
                """
                UPDATE expense_claims 
                SET amount=?, description=?, category_id=?, expense_date=?, 
                    receipt_url=?, quarter=?, fiscal_year=?, updated_at=GETDATE()
                WHERE expense_id=?
                """,
                (amount, description, category_id, expense_date_str, receipt_url, submit_q, submit_fy, expense_id)
            )
            conn.commit()
            
            logger.info(f"[EXPENSES] Claim #{expense_id} updated by {emp_no}")
            return jsonify({'success': True, 'message': 'Expense updated successfully'})
            
        finally:
            cursor.close()
            conn.close()
            
    except Exception as e:
        logger.error(f"Error in PUT /api/expenses/{expense_id}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@expenses_bp.route('/api/expenses/<int:expense_id>', methods=['DELETE'])
@_login_required
def delete_expense(expense_id):
    """DELETE /api/expenses/<expense_id> — Delete an expense claim (only if status is Pending Manager)."""
    try:
        emp_no = session.get('emp_no')
        conn = get_connection()
        cursor = conn.cursor()
        
        try:
            # Check if expense exists and belongs to user and is deletable
            cursor.execute(
                "SELECT status, employee_id, receipt_url FROM expense_claims WHERE expense_id = ?",
                (expense_id,)
            )
            row = cursor.fetchone()
            
            if not row:
                return jsonify({'success': False, 'error': 'Expense not found'}), 404
            
            status, owner_id, receipt_url = row[0], row[1], row[2]
            
            if str(owner_id) != str(emp_no):
                return jsonify({'success': False, 'error': 'Unauthorized'}), 403
            
            if status != 'Pending Manager':
                return jsonify({'success': False, 'error': 'Cannot delete expense after manager approval'}), 400
            
            # Delete from database
            cursor.execute("DELETE FROM expense_claims WHERE expense_id = ?", (expense_id,))
            conn.commit()
            
            # Delete receipt from blob storage
            if receipt_url:
                try:
                    blob_svc = _get_blob_service_client()
                    container = blob_svc.get_container_client(AZURE_STORAGE_CONTAINER_NAME)
                    blob = container.get_blob_client(receipt_url)
                    blob.delete_blob(delete_snapshots="include")
                except:
                    pass  # Ignore if blob doesn't exist
            
            logger.info(f"[EXPENSES] Claim #{expense_id} deleted by {emp_no}")
            return jsonify({'success': True, 'message': 'Expense deleted successfully'})
            
        finally:
            cursor.close()
            conn.close()
            
    except Exception as e:
        logger.error(f"Error in DELETE /api/expenses/{expense_id}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500
