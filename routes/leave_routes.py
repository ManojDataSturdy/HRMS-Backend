
from flask import Blueprint
from controllers.leave_controller import LeaveController
from middleware.auth_middleware import login_required, check_role

leave_bp = Blueprint('leave_new', __name__)

@leave_bp.route('/api/leave/apply', methods=['POST'])
@login_required
def apply():
    return LeaveController.apply_leave()

@leave_bp.route('/api/leave/my', methods=['GET'])
@login_required
def my_leaves():
    return LeaveController.get_my_leaves()

@leave_bp.route('/api/leave/team', methods=['GET'])
@leave_bp.route('/api/leaves/team', methods=['GET'])
@login_required
@check_role(['MANAGER', 'ADMIN'])
def team_leaves():
    return LeaveController.get_team_leaves()

@leave_bp.route('/api/manager-approval-history', methods=['GET'])
@login_required
@check_role(['MANAGER', 'ADMIN'])
def approval_history():
    return LeaveController.get_manager_approval_history()

@leave_bp.route('/api/leave/<int:id>/approve', methods=['POST'])
@login_required
@check_role(['MANAGER', 'ADMIN'])
def approve(id):
    # Reuse update logic with status='Approved'
    from flask import request
    request.json['status'] = 'Approved'
    return LeaveController.update_status(id)

@leave_bp.route('/api/leave/<int:id>/reject', methods=['POST'])
@login_required
@check_role(['MANAGER', 'ADMIN'])
def reject(id):
    # Reuse update logic with status='Rejected'
    from flask import request
    request.json['status'] = 'Rejected'
    return LeaveController.update_status(id)
