
from flask import request, jsonify, session
from middleware.auth_middleware import check_role
from employee_details import get_employee_details_by_id, upsert_employee_details, get_employee_details_by_email
from db_connection import get_connection

class HRController:
    
    @staticmethod
    def get_all_employees():
        """Retrieve all employees (Admin only)."""
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT e.EmpID, e.EmpName, COALESCE(els.Emp_Email, '') as EmailID, '' as MobileNo, e.ManagerName 
            FROM Employees_hierarchy e
            LEFT JOIN Employee_Leave_Summary els ON e.EmpID = els.Emp_No
        """)
        rows = cursor.fetchall()
        employees = [dict(zip(['emp_no', 'emp_name', 'email', 'mobile', 'manager'], row)) for row in rows]
        return jsonify({'success': True, 'employees': employees})

    @staticmethod
    def create_employee():
        """Create a new employee record (Admin only)."""
        data = request.json
        # This would involve adding to employee_details AND hierarchy AND roles
        # For now, we'll use the existing upsert logic if it's sufficient
        email = data.get('email_id')
        if not email:
            return jsonify({'success': False, 'error': 'Email is required'}), 400
            
        result, error = upsert_employee_details(email, data)
        if error:
            return jsonify({'success': False, 'error': error}), 400
            
        return jsonify({'success': True, 'data': result, 'message': 'Employee created successfully'})

    @staticmethod
    def assign_manager():
        """Assign manager to employee (Admin only)."""
        data = request.json
        emp_no = data.get('emp_no')
        manager_id = data.get('manager_id')
        
        if not emp_no or not manager_id:
            return jsonify({'success': False, 'error': 'Missing emp_no or manager_id'}), 400
            
        conn = get_connection()
        cursor = conn.cursor()
        try:
            # Update hierarchy
            # First get manager name
            cursor.execute("SELECT EmpName FROM Employees_hierarchy WHERE EmpID = ?", (manager_id,))
            mgr_row = cursor.fetchone()
            if not mgr_row:
                return jsonify({'success': False, 'error': 'Manager not found'}), 404
            
            mgr_name = mgr_row[0]
            cursor.execute("UPDATE Employees_hierarchy SET ManagerID = ?, ManagerName = ? WHERE EmpID = ?", (manager_id, mgr_name, emp_no))
            # Also update employee_details if applicable
            cursor.execute("UPDATE employee_details SET manager_name = ? WHERE employee_id = ?", (mgr_name, emp_no))
            
            conn.commit()
            return jsonify({'success': True, 'message': 'Manager assigned successfully'})
        except Exception as e:
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def assign_role():
        """Assign standardized role to employee (Admin only)."""
        data = request.json
        emp_no = data.get('emp_no')
        role_name = data.get('role', '').upper() # EMPLOYEE, MANAGER, FINANCE, ADMIN
        
        if role_name not in ['EMPLOYEE', 'MANAGER', 'FINANCE', 'ADMIN']:
            return jsonify({'success': False, 'error': 'Invalid role name'}), 400
            
        conn = get_connection()
        cursor = conn.cursor()
        try:
            # Get role ID (standardized)
            cursor.execute("SELECT Role_id FROM Roles WHERE Role_Name = ?", (role_name,))
            role_row = cursor.fetchone()
            if not role_row:
                # If not found, try the camel case versions already in the DB
                alt_roles = {'ADMIN': 'Admin', 'MANAGER': 'Manager', 'FINANCE': 'Finance'}
                cursor.execute("SELECT Role_id FROM Roles WHERE Role_Name = ?", (alt_roles.get(role_name, role_name),))
                role_row = cursor.fetchone()
            
            if not role_row:
                return jsonify({'success': False, 'error': 'Role definition not found in DB'}), 404
            
            role_id = role_row[0]
            
            # Upsert into Employee_Role_Map
            cursor.execute("DELETE FROM Employee_Role_Map WHERE EmpID = ?", (emp_no,))
            cursor.execute("INSERT INTO Employee_Role_Map (EmpID, Role_ID) VALUES (?, ?)", (emp_no, role_id))
            
            conn.commit()
            return jsonify({'success': True, 'message': f'Role {role_name} assigned successfully'})
        except Exception as e:
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500
