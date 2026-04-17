
from flask import Blueprint, request
from controllers.expense_controller import ExpenseController
from middleware.auth_middleware import login_required, check_role

expense_bp = Blueprint('expense_new', __name__)

# Employee routes
@expense_bp.route('/api/expenses/upload', methods=['POST'])
@login_required
@check_role(['EMPLOYEE', 'MANAGER', 'FINANCE', 'ADMIN'])
def upload():
    return ExpenseController.upload_receipt()

@expense_bp.route('/api/expenses/view/<path:blob_path>')
@login_required
def view_doc(blob_path):
    return ExpenseController.view_blob(blob_path)

@expense_bp.route('/api/expenses/my-drafts', methods=['GET'])
@login_required
def drafts():
    return ExpenseController.get_my_drafts()

@expense_bp.route('/api/expenses/create-batch', methods=['POST'])
@login_required
def create_batch():
    return ExpenseController.create_batch()

@expense_bp.route('/api/expenses/my', methods=['GET'])
@login_required
def my_claims():
    return ExpenseController.get_my_claims()

@expense_bp.route('/api/expenses/<int:tx_id>', methods=['PUT', 'DELETE'])
@login_required
def handle_draft(tx_id):
    if request.method == 'PUT':
        return ExpenseController.update_draft(tx_id)
    else:
        return ExpenseController.delete_draft(tx_id)

@expense_bp.route('/api/expenses/group/<int:group_id>', methods=['GET', 'PATCH', 'DELETE'])
@login_required
def handle_group(group_id):
    if request.method == 'GET':
        return ExpenseController.get_group_details(group_id)
    elif request.method == 'PATCH':
        return ExpenseController.update_batch_items(group_id)
    else:
        return ExpenseController.dismantle_batch(group_id)

@expense_bp.route('/api/expenses/submit-batch/<int:group_id>', methods=['POST'])
@login_required
def submit_batch(group_id):
    return ExpenseController.submit_batch(group_id)

# Manager routes
@expense_bp.route('/api/expenses/team-submissions', methods=['GET'])
@expense_bp.route('/api/expenses/queue', methods=['GET'])
@login_required
@check_role(['MANAGER', 'ADMIN'])
def team_submissions():
    return ExpenseController.get_team_submissions()

@expense_bp.route('/api/expenses/manager-approve/<int:group_id>', methods=['POST'])
@login_required
@check_role(['MANAGER', 'ADMIN'])
def manager_approve(group_id):
    return ExpenseController.manager_approve(group_id)

@expense_bp.route('/api/expenses/finance-queue', methods=['GET'])
@login_required
@check_role(['FINANCE', 'ADMIN'])
def finance_queue():
    from db_connection import get_connection
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT g.id, g.emp_id, eh.EmpName, g.title, g.status, g.created_at
        FROM hrms.expense_groups g
        JOIN Employees_hierarchy eh ON g.emp_id = eh.EmpID
        WHERE g.status = 'MANAGER_APPROVED'
    """)
    rows = cursor.fetchall()
    submissions = [dict(zip(['id', 'employee_id', 'employee_name', 'batch_name', 'status', 'created_at'], row)) for row in rows]
    for sub in submissions:
        cursor.execute("SELECT SUM(amount) FROM hrms.expense_transactions WHERE expense_id = ?", (sub['id'],))
        total = cursor.fetchone()[0] or 0
        sub['total_amount'] = float(total)
    from flask import jsonify
    return jsonify({'success': True, 'queue': submissions})

@expense_bp.route('/api/expenses/finance-approve/<int:group_id>', methods=['POST'])
@login_required
@check_role(['FINANCE', 'ADMIN'])
def finance_approve(group_id):
    return ExpenseController.finance_approve(group_id)

@expense_bp.route('/api/expenses/reimburse/<int:group_id>', methods=['POST'])
@login_required
@check_role(['FINANCE', 'ADMIN'])
def reimburse(group_id):
    return ExpenseController.reimburse(group_id)

@expense_bp.route('/api/expenses/finance-stats', methods=['GET'])
@login_required
@check_role(['FINANCE', 'ADMIN'])
def finance_stats():
    return ExpenseController.get_finance_stats()
@expense_bp.route('/api/expenses/update-receipt/<int:tx_id>', methods=['POST'])
@login_required
def update_receipt(tx_id):
    return ExpenseController.update_receipt(tx_id)

@expense_bp.route('/api/expenses/finance-claims', methods=['GET'])
@login_required
@check_role(['FINANCE', 'ADMIN'])
def finance_claims():
    return ExpenseController.get_finance_claims()

@expense_bp.route('/api/expenses/finance-analytics', methods=['GET'])
@login_required
@check_role(['FINANCE', 'ADMIN'])
def finance_analytics():
    return ExpenseController.get_finance_analytics()

@expense_bp.route('/api/expenses/export/csv', methods=['GET'])
@login_required
@check_role(['FINANCE', 'ADMIN'])
def export_csv():
    return ExpenseController.export_csv()

@expense_bp.route('/api/expenses/export/pdf', methods=['GET'])
@login_required
@check_role(['FINANCE', 'ADMIN'])
def export_pdf():
    return ExpenseController.export_pdf()
