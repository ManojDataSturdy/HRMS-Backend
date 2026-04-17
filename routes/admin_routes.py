from flask import Blueprint
from controllers.admin_controller import (
    get_dashboard_stats, get_employees, get_next_employee_id, create_employee, bulk_create_employees, update_employee_role,
    update_employee_manager, update_employee_status, get_employee_summary,
    get_leave_types, add_leave_type, update_leave_type, delete_leave_type,
    get_leave_policy, upsert_leave_policy, get_leave_balances, bulk_update_balances,
    get_expense_categories, add_expense_category, update_expense_category, delete_expense_category,
    get_all_leave_requests, get_manager_leave_requests, approve_leave_admin, reject_leave_admin, cancel_leave_admin,
    get_all_expense_claims, override_approve_expense, override_reject_expense,
    get_roles_with_counts, get_employees_by_role, create_custom_role, assign_role,
    get_org_chart
)
from middleware.auth_middleware import login_required, check_role

admin_bp = Blueprint('admin_bp', __name__, url_prefix='/api/admin')

# Dashboard
admin_bp.route('/dashboard-stats', methods=['GET'])(login_required(check_role(['ADMIN'])(get_dashboard_stats)))

# Employees
admin_bp.route('/employees', methods=['GET'])(login_required(check_role(['ADMIN'])(get_employees)))
admin_bp.route('/employees/next-id', methods=['GET'])(login_required(check_role(['ADMIN'])(get_next_employee_id)))
admin_bp.route('/employees', methods=['POST'])(login_required(check_role(['ADMIN'])(create_employee)))
admin_bp.route('/employees/bulk-create', methods=['POST'])(login_required(check_role(['ADMIN'])(bulk_create_employees)))
admin_bp.route('/employees/<emp_id>/role', methods=['PUT'])(login_required(check_role(['ADMIN'])(update_employee_role)))
admin_bp.route('/employees/<emp_id>/manager', methods=['PUT'])(login_required(check_role(['ADMIN'])(update_employee_manager)))
admin_bp.route('/employees/<emp_id>/status', methods=['PUT'])(login_required(check_role(['ADMIN'])(update_employee_status)))
admin_bp.route('/employees/<emp_id>/summary', methods=['GET'])(login_required(check_role(['ADMIN'])(get_employee_summary)))

# Leave Types & Policy
admin_bp.route('/leave-types', methods=['GET'])(login_required(check_role(['ADMIN'])(get_leave_types)))
admin_bp.route('/leave-types', methods=['POST'])(login_required(check_role(['ADMIN'])(add_leave_type)))
admin_bp.route('/leave-types/<id>', methods=['PUT'])(login_required(check_role(['ADMIN'])(update_leave_type)))
admin_bp.route('/leave-types/<id>', methods=['DELETE'])(login_required(check_role(['ADMIN'])(delete_leave_type)))
admin_bp.route('/leave-policy/<leave_type_id>', methods=['GET'])(login_required(check_role(['ADMIN'])(get_leave_policy)))
admin_bp.route('/leave-policy', methods=['POST'])(login_required(check_role(['ADMIN'])(upsert_leave_policy)))
admin_bp.route('/leave-balances/<leave_type_id>', methods=['GET'])(login_required(check_role(['ADMIN'])(get_leave_balances)))
admin_bp.route('/leave-balances', methods=['PUT'])(login_required(check_role(['ADMIN'])(bulk_update_balances)))

# Expense Categories
admin_bp.route('/expense-categories', methods=['GET'])(login_required(check_role(['ADMIN'])(get_expense_categories)))
admin_bp.route('/expense-categories', methods=['POST'])(login_required(check_role(['ADMIN'])(add_expense_category)))
admin_bp.route('/expense-categories/<id>', methods=['PUT'])(login_required(check_role(['ADMIN'])(update_expense_category)))
admin_bp.route('/expense-categories/<id>', methods=['DELETE'])(login_required(check_role(['ADMIN'])(delete_expense_category)))

# Leave Requests
admin_bp.route('/leave-requests', methods=['GET'])(login_required(check_role(['ADMIN'])(get_all_leave_requests)))
admin_bp.route('/manager-leaves', methods=['GET'])(login_required(check_role(['ADMIN'])(get_manager_leave_requests)))
admin_bp.route('/leave-requests/<id>/approve', methods=['POST'])(login_required(check_role(['ADMIN'])(approve_leave_admin)))
admin_bp.route('/leave-requests/<id>/reject', methods=['POST'])(login_required(check_role(['ADMIN'])(reject_leave_admin)))
admin_bp.route('/leave-requests/<id>/cancel', methods=['POST'])(login_required(check_role(['ADMIN'])(cancel_leave_admin)))

# Expense Claims
admin_bp.route('/expense-claims', methods=['GET'])(login_required(check_role(['ADMIN'])(get_all_expense_claims)))
admin_bp.route('/expense-claims/<id>/override-approve', methods=['POST'])(login_required(check_role(['ADMIN'])(override_approve_expense)))
admin_bp.route('/expense-claims/<id>/override-reject', methods=['POST'])(login_required(check_role(['ADMIN'])(override_reject_expense)))

# Roles
admin_bp.route('/roles', methods=['GET'])(login_required(check_role(['ADMIN'])(get_roles_with_counts)))
admin_bp.route('/roles/<role_id>/employees', methods=['GET'])(login_required(check_role(['ADMIN'])(get_employees_by_role)))
admin_bp.route('/roles', methods=['POST'])(login_required(check_role(['ADMIN'])(create_custom_role)))
admin_bp.route('/roles/<emp_id>/assign', methods=['PUT'])(login_required(check_role(['ADMIN'])(assign_role)))

# Org Chart
admin_bp.route('/org-chart', methods=['GET'])(login_required(check_role(['ADMIN'])(get_org_chart)))
