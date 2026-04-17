
from flask import request, jsonify, session
from middleware.auth_middleware import login_required, check_role
from db_connection import (
    get_connection, get_employee_leave_summary, get_leave_history, 
    submit_leave_application, update_leave_application_status
)

class LeaveController:
    
    @staticmethod
    def apply_leave():
        emp_no = session.get('emp_no')
        data = request.json
        # Roles for bypass logic
        roles = session.get('roles', [])
        is_manager = any(r.lower() in ['manager', 'team lead', 'director', 'admin'] for r in roles)
        
        try:
            from assistant import get_employee_leave_form_data
            # Fetch complete employee/manager context for the legacy submission function
            form_data = get_employee_leave_form_data(emp_no)
            if not form_data.get('success'):
                return jsonify({'success': False, 'error': 'Could not fetch employee details'})
                
            emp_name = form_data.get('emp_name')
            manager = form_data.get('manager')
            remaining = form_data.get('leave_balance', {})
            
            # Use bypass status if manager
            status = "Pending Admin" if is_manager else None
            
            # Standardize data for submit_leave_application
            # Signature: (emp_no, emp_name, manager, leave_type, date_from, date_to, num_days, reason, remaining_leaves, email_html, status)
            app_result = submit_leave_application(
                emp_no, 
                emp_name,
                manager,
                data.get('leave_type'), 
                data.get('date_from'), 
                data.get('date_to'), 
                data.get('no_of_days'),
                data.get('reason'),
                remaining,
                None, # email_html
                status
            )
            
            success = app_result is not None
            return jsonify({'success': success, 'message': 'Applied' if success else 'Failed', 'application_id': app_result.get('application_id') if app_result else None})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def get_my_leaves():
        emp_no = session.get('emp_no')
        leaves = get_leave_history(emp_no)
        # Standardize for JSON
        return jsonify({'success': True, 'leaves': leaves})

    @staticmethod
    def get_team_leaves():
        emp_no = session.get('emp_no')
        conn = get_connection()
        cursor = conn.cursor()
        
        # Get employees reporting to this manager
        cursor.execute("SELECT EmpID FROM Employees_hierarchy WHERE ManagerID = ?", (emp_no,))
        team_ids = [row[0] for row in cursor.fetchall()]
        
        if not team_ids:
            return jsonify({'success': True, 'leaves': []})
            
        placeholders = ', '.join(['?' for _ in team_ids])
        # List columns explicitly and cast dates to avoid ODBC type -155 error
        query = f"""
            SELECT 
                application_id, emp_no, employee_name, manager, manager_email, 
                leave_type, no_of_days, date_from, date_to, 
                CAST(applied_date AS DATETIME2) as applied_date, 
                reason, status, 
                CAST(approval_date AS DATETIME2) as approval_date, 
                approved_by, approval_comments, 
                CAST(rejection_date AS DATETIME2) as rejection_date, 
                rejection_reason,
                CAST(created_date AS DATETIME2) as created_date,
                CAST(updated_date AS DATETIME2) as updated_date
            FROM leave_applications_details 
            WHERE emp_no IN ({placeholders}) 
            ORDER BY created_date DESC
        """
        cursor.execute(query, team_ids)
        
        columns = [column[0] for column in cursor.description]
        rows = cursor.fetchall()
        leaves = [dict(zip(columns, row)) for row in rows]
        
        # Format dates
        for leaf in leaves:
            for k, v in leaf.items():
                if hasattr(v, 'isoformat'):
                    leaf[k] = v.isoformat()
                elif isinstance(v, (datetime, date)):
                    leaf[k] = v.isoformat()
        
        return jsonify({'success': True, 'leaves': leaves})

    @staticmethod
    def update_status(application_id):
        emp_no = session.get('emp_no')
        data = request.json
        status = data.get('status') # 'Approved' or 'Rejected'
        comments = data.get('comments', '')
        
        try:
            # We need the token for the existing update_leave_application_status or we modify it
            # Let's use a simpler update in the controller for direct API
            conn = get_connection()
            cursor = conn.cursor()
            
            # Simple direct update
            cursor.execute("""
                UPDATE leave_applications_details 
                SET status = ?, approval_comments = ?, approved_by = ?, approval_date = GETDATE()
                WHERE application_id = ?
            """, (status, comments, emp_no, application_id))
            
            conn.commit()
            return jsonify({'success': True, 'message': f'Status updated to {status}'})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
    @staticmethod
    def get_manager_approval_history():
        emp_no = session.get('emp_no')
        if not emp_no:
            return jsonify({'success': False, 'error': 'Not logged in'}), 401
            
        try:
            conn = get_connection()
            cursor = conn.cursor()
            
            # Get team IDs reporting to this manager
            cursor.execute("SELECT EmpID FROM Employees_hierarchy WHERE ManagerID = ?", (emp_no,))
            team_ids = [row[0] for row in cursor.fetchall()]
            
            if not team_ids:
                return jsonify({'success': True, 'history': []})
                
            placeholders = ', '.join(['?' for _ in team_ids])
            # Query processed leaves for team with proper JOINs for names
            query = f"""
                SELECT 
                    l.application_id, 
                    l.emp_no, 
                    e.EmpName as employee_name, 
                    lt.leave_name as leave_type, 
                    l.date_from, 
                    l.date_to, 
                    l.status, 
                    CAST(l.action_date AS DATETIME2) as approval_date, 
                    l.reason, 
                    l.approval_comments
                FROM leave_applications_details l
                JOIN Employees_hierarchy e ON l.emp_no = e.EmpID
                LEFT JOIN leave_types lt ON l.leave_type_id = lt.leave_type_id
                WHERE l.emp_no IN ({placeholders}) 
                AND l.status IN ('Approved', 'Rejected')
                ORDER BY l.action_date DESC
            """
            
            cursor.execute(query, team_ids)
            columns = [column[0] for column in cursor.description]
            rows = cursor.fetchall()
            
            history = []
            for row in rows:
                record = dict(zip(columns, row))
                history.append({
                    'id': str(record['application_id']),
                    'emp_no': record['emp_no'],
                    'emp_name': record['employee_name'],
                    'leave_type': record['leave_type'],
                    'date_from': record['date_from'].isoformat() if hasattr(record['date_from'], 'isoformat') else str(record['date_from']),
                    'date_to': record['date_to'].isoformat() if hasattr(record['date_to'], 'isoformat') else str(record['date_to']),
                    'status': record['status'],
                    'processed_date': (record['approval_date'].isoformat() if hasattr(record['approval_date'], 'isoformat') else str(record['approval_date'])) if record['approval_date'] else None,
                    'reason': record['reason'],
                    'manager_comments': record['approval_comments']
                })
                
            return jsonify({'success': True, 'history': history})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
        finally:
            if 'cursor' in locals() and cursor: cursor.close()
            if 'conn' in locals() and conn: conn.close()
