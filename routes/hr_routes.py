
from flask import Blueprint
from controllers.hr_controller import HRController
from middleware.auth_middleware import login_required, check_role

hr_bp = Blueprint('hr_new', __name__)

@hr_bp.route('/api/employees', methods=['GET'])
@login_required
@check_role(['ADMIN'])
def list_employees():
    return HRController.get_all_employees()

@hr_bp.route('/api/employees/create', methods=['POST'])
@login_required
@check_role(['ADMIN'])
def create_employee():
    return HRController.create_employee()

@hr_bp.route('/api/employees/assign-manager', methods=['PUT'])
@login_required
@check_role(['ADMIN'])
def assign_manager():
    return HRController.assign_manager()

@hr_bp.route('/api/employees/assign-role', methods=['PUT'])
@login_required
@check_role(['ADMIN'])
def assign_role():
    return HRController.assign_role()
