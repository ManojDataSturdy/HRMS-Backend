
from functools import wraps
from flask import session, jsonify, request
import logging

logger = logging.getLogger(__name__)

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'emp_no' not in session:
            return jsonify({'success': False, 'error': 'Not logged in', 'redirect': '/login'}), 401
        return f(*args, **kwargs)
    return decorated_function

def check_role(allowed_roles):
    """
    Decorator to check if the logged in user has any of the allowed roles.
    Allowed roles can be: 'EMPLOYEE', 'MANAGER', 'FINANCE', 'ADMIN'
    """
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if 'emp_no' not in session:
                return jsonify({'success': False, 'error': 'Not logged in'}), 401
            
            user_roles = session.get('roles', [])
            # Map existing roles to the standardized ones requested
            # Existing: Director, Manager, Admin, Finance, etc.
            
            # Simple mapping logic
            mapped_roles = set()
            for r in user_roles:
                r_upper = r.upper()
                if r_upper in ['ADMIN', 'DIRECTOR']:
                    mapped_roles.add('ADMIN')
                if r_upper in ['MANAGER', 'TEAM LEAD', 'DIRECTOR']:
                    mapped_roles.add('MANAGER')
                if r_upper == 'FINANCE':
                    mapped_roles.add('FINANCE')
            
            # Default role
            mapped_roles.add('EMPLOYEE')
            
            if not any(role in allowed_roles for role in mapped_roles):
                logger.warning(f"Unauthorized access attempt by {session.get('emp_no')} with roles {user_roles}. Required: {allowed_roles}")
                return jsonify({'success': False, 'error': f'Unauthorized: Required role missing ({", ".join(allowed_roles)})'}), 403
                
            return f(*args, **kwargs)
        return decorated_function
    return decorator
