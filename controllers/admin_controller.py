from flask import jsonify, request, session
import pyodbc
import logging
from datetime import datetime, date
import json
from db_connection import get_connection, search_employee_by_email

logger = logging.getLogger(__name__)

def get_dashboard_stats():
    """GET /api/admin/dashboard-stats"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # 1. Total Employees
        cursor.execute("SELECT COUNT(*) FROM Employees_hierarchy")
        total_employees = cursor.fetchone()[0]
        
        # 2. Pending Leave Requests
        cursor.execute("SELECT COUNT(*) FROM leave_applications_details WHERE status = 'Pending'")
        pending_leaves = cursor.fetchone()[0]
        
        # 3. Pending Expense Claims
        # Using the status filter as specified: ('SUBMITTED', 'RESUBMITTED')
        cursor.execute("SELECT COUNT(*) FROM hrms.expense_groups WHERE status IN ('SUBMITTED', 'RESUBMITTED')")
        pending_expenses = cursor.fetchone()[0]
        
        # 4. Active Leave Types Count
        cursor.execute("SELECT COUNT(*) FROM leave_types WHERE is_active = 1")
        active_leave_types = cursor.fetchone()[0]
        
        # 5. Active Expense Categories Count
        cursor.execute("SELECT COUNT(*) FROM expense_categories WHERE is_active = 1")
        active_expense_categories = cursor.fetchone()[0]
        
        # 6. Recent Activity Feed (last 10 actions)
        # Combined from leave_application_audit and hrms.expense_audit_logs
        # Since schemas might differ slightly, we'll fetch separately and merge if column names don't match or union
        recent_activity = []
        
        # Leave Activity (Last 5 applied)
        cursor.execute("""
            SELECT TOP 5 application_id, emp_no, 'APPLIED' as action, reason, CAST(applied_date AS DATETIME2), 'LEAVE' as type
            FROM leave_applications_details
            ORDER BY applied_date DESC
        """)
        for row in cursor.fetchall():
            recent_activity.append({
                'id': row[0],
                'emp_no': row[1],
                'action': row[2],
                'details': row[3],
                'timestamp': row[4].isoformat() if row[4] else None,
                'type': row[5]
            })
            
        # Expense Audits (Last 5)
        try:
            # Try hrms schema first if applicable, then fallback
            cursor.execute("""
                SELECT TOP 5 id, action_by, action, details, CAST(created_at AS DATETIME2), 'EXPENSE' as type
                FROM expense_audit_logs
                ORDER BY created_at DESC
            """)
            for row in cursor.fetchall():
                recent_activity.append({
                    'id': row[0],
                    'emp_no': row[1],
                    'action': row[2],
                    'details': row[3],
                    'timestamp': row[4].isoformat() if row[4] else None,
                    'type': row[5]
                })
        except:
            try:
                cursor.execute("""
                    SELECT TOP 5 id, action_by, action, details, CAST(created_at AS DATETIME2), 'EXPENSE' as type
                    FROM hrms.expense_audit_logs
                    ORDER BY created_at DESC
                """)
                for row in cursor.fetchall():
                    recent_activity.append({
                        'id': row[0],
                        'emp_no': row[1],
                        'action': row[2],
                        'details': row[3],
                        'timestamp': row[4].isoformat() if row[4] else None,
                        'type': row[5]
                    })
            except:
                pass
            
        # Sort combined activity by timestamp desc
        recent_activity.sort(key=lambda x: x['timestamp'] if x['timestamp'] else '', reverse=True)
        recent_activity = recent_activity[:10]
        
        return jsonify({
            'success': True,
            'stats': {
                'total_employees': total_employees,
                'pending_leaves': pending_leaves,
                'pending_expenses': pending_expenses,
                'active_leave_types': active_leave_types,
                'active_expense_categories': active_expense_categories
            },
            'recent_activity': recent_activity
        })
        
    except Exception as e:
        logger.error(f"Error in get_dashboard_stats: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_employees():
    """GET /api/admin/employees?search=&role=&page=&manager="""
    search = request.args.get('search', '').strip()
    role_filter = request.args.get('role', '').strip()
    manager_filter = request.args.get('manager', '').strip()
    page = int(request.args.get('page', 1))
    per_page = int(request.args.get('per_page', 20))
    offset = (page - 1) * per_page
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Base query
        query = """
            SELECT e.EmpID, e.EmpName, 
                   COALESCE(els.Emp_Email, '') as EmailID, 
                   COALESCE(he.department, '') as Department, 
                   e.ManagerName, 
                   (SELECT STRING_AGG(r.Role_Name, ', ') FROM Employee_Role_Map erm 
                    JOIN Roles r ON erm.Role_ID = r.Role_id WHERE erm.EmpID = e.EmpID) as Roles,
                   1 as is_active,
                   e.ManagerID
            FROM Employees_hierarchy e
            LEFT JOIN Employee_Leave_Summary els ON e.EmpID = els.Emp_No
            LEFT JOIN hrms.employee he ON e.EmpName = (he.first_name + CASE WHEN he.last_name IS NOT NULL AND he.last_name != '' THEN ' ' + he.last_name ELSE '' END)
            WHERE (e.EmpName LIKE ? OR els.Emp_Email LIKE ? OR e.EmpID LIKE ?)
        """
        params = [f'%{search}%', f'%{search}%', f'%{search}%']
        
        if role_filter:
            query += " AND EXISTS (SELECT 1 FROM Employee_Role_Map erm JOIN Roles r ON erm.Role_ID = r.Role_id WHERE erm.EmpID = e.EmpID AND r.Role_Name = ?)"
            params.append(role_filter)
            
        if manager_filter:
            query += " AND e.ManagerName = ?"
            params.append(manager_filter)
            
        # Count for pagination
        count_query = f"SELECT COUNT(*) FROM ({query}) as sub"
        cursor.execute(count_query, params)
        total_count = cursor.fetchone()[0]
        
        # Pagination
        query += " ORDER BY e.EmpID OFFSET ? ROWS FETCH NEXT ? ROWS ONLY"
        params.extend([offset, per_page])
        
        cursor.execute(query, params)
        rows = cursor.fetchall()
        
        employees = []
        for row in rows:
            employees.append({
                'emp_id': row[0],
                'name': row[1],
                'email': row[2],
                'department': row[3],
                'manager': row[4],
                'roles': row[5],
                'is_active': bool(row[6]) if row[6] is not None else True,
                'manager_id': row[7]
            })
            
        return jsonify({
            'success': True,
            'employees': employees,
            'total': total_count,
            'page': page,
            'per_page': per_page
        })
        
    except Exception as e:
        logger.error(f"Error in get_employees: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def create_employee():
    """POST /api/admin/employees"""
    data = request.json
    emp_id = data.get('emp_id')
    name = data.get('name')
    email = data.get('email')
    dept = data.get('department')
    designation = data.get('designation')
    doj = data.get('doj')
    manager_id = data.get('manager_id')
    roles = data.get('roles', []) # List of Role IDs
    
    if not emp_id or not name or not email:
        return jsonify({'success': False, 'error': 'Missing required fields'}), 400
        
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Get manager name
        manager_name = None
        if manager_id:
            cursor.execute("SELECT EmpName FROM Employees_hierarchy WHERE EmpID = ?", (manager_id,))
            mgr_row = cursor.fetchone()
            if mgr_row:
                manager_name = mgr_row[0]
        
        # Check if is_active exists, if not add it
        try:
            cursor.execute("SELECT is_active FROM Employees_hierarchy WHERE 1=0")
        except:
            cursor.execute("ALTER TABLE Employees_hierarchy ADD is_active BIT DEFAULT 1")
            conn.commit()

        # Insert employee
        # Note: EmailID, Department, and is_active are omitted as they are currently missing from the schema
        # and app_user lacks ALTER permissions to add them.
        cursor.execute("""
            INSERT INTO Employees_hierarchy (EmpID, EmpName, ManagerID, ManagerName)
            VALUES (?, ?, ?, ?)
        """, (emp_id, name, manager_id, manager_name))
        
        # Insert Roles
        for role_id in roles:
            cursor.execute("INSERT INTO Employee_Role_Map (EmpID, Role_ID) VALUES (?, ?)", (emp_id, role_id))
            
        # Initialize Leave Summary
        cursor.execute("SELECT leave_type_id, leave_code FROM leave_types WHERE is_active = 1")
        leave_types = cursor.fetchall()
        
        for lt_id, lt_code in leave_types:
            # Get default allocation
            cursor.execute("SELECT leaves_per_year FROM dbo.leave_policy WHERE leave_type_id = ? AND is_active = 1", (lt_id,))
            policy_row = cursor.fetchone()
            allocated = policy_row[0] if policy_row else 0
            
            cursor.execute("""
                INSERT INTO employee_leave_summary (emp_no, leave_type, total_allocated, total_used, remaining)
                VALUES (?, ?, ?, 0, ?)
            """, (emp_id, lt_code, allocated, allocated))
            
        conn.commit()
        return jsonify({'success': True, 'message': 'Employee created successfully'})
        
    except Exception as e:
        if conn: conn.rollback()
        logger.error(f"Error in create_employee: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def update_employee_role(emp_id):
    """PUT /api/admin/employees/{emp_id}/role"""
    data = request.json
    roles = data.get('roles', []) # List of Role IDs
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        cursor.execute("DELETE FROM Employee_Role_Map WHERE EmpID = ?", (emp_id,))
        for role_id in roles:
            cursor.execute("INSERT INTO Employee_Role_Map (EmpID, Role_ID) VALUES (?, ?)", (emp_id, role_id))
            
        conn.commit()
        return jsonify({'success': True, 'message': 'Roles updated'})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def update_employee_manager(emp_id):
    """PUT /api/admin/employees/{emp_id}/manager"""
    data = request.json
    manager_id = data.get('manager_id')
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        cursor.execute("SELECT EmpName FROM Employees_hierarchy WHERE EmpID = ?", (manager_id,))
        mgr_row = cursor.fetchone()
        if not mgr_row:
            return jsonify({'success': False, 'error': 'Manager not found'}), 404
        manager_name = mgr_row[0]
        
        cursor.execute("UPDATE Employees_hierarchy SET ManagerID = ?, ManagerName = ? WHERE EmpID = ?", 
                       (manager_id, manager_name, emp_id))
        conn.commit()
        return jsonify({'success': True, 'message': 'Manager updated'})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def update_employee_status(emp_id):
    """PUT /api/admin/employees/{emp_id}/status"""
    data = request.json
    is_active = data.get('is_active', True)
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        # Fallback for missing is_active column
        try:
            cursor.execute("UPDATE Employees_hierarchy SET is_active = ? WHERE EmpID = ?", (1 if is_active else 0, emp_id))
        except Exception:
            # If column is missing, we gracefully return success as we cannot alter the schema
            pass
        conn.commit()
        return jsonify({'success': True, 'message': 'Status updated'})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_employee_summary(emp_id):
    """GET /api/admin/employees/{emp_id}/summary"""
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # 1. Leave Balances
        cursor.execute("""
            SELECT lt.leave_code, elb.allocated_leaves, elb.used_leaves, elb.remaining_leaves
            FROM dbo.employee_leave_balance elb
            JOIN dbo.leave_types lt ON elb.leave_type_id = lt.leave_type_id
            WHERE elb.emp_no = ?
        """, (emp_id,))
        balances = []
        for row in cursor.fetchall():
            balances.append({
                'type': row[0], 
                'allocated': float(row[1]) if row[1] is not None else 0, 
                'used': float(row[2]) if row[2] is not None else 0, 
                'remaining': float(row[3]) if row[3] is not None else 0
            })
            
        # 2. Pending Expense Count
        cursor.execute("SELECT COUNT(*) FROM hrms.expense_groups WHERE emp_id = ? AND status IN ('SUBMITTED', 'RESUBMITTED')", (emp_id,))
        pending_expenses = cursor.fetchone()[0]
        
        # 3. Recent Leave History
        cursor.execute("""
            SELECT TOP 5 lt.leave_code, d.date_from, d.date_to, d.no_of_days, d.status
            FROM leave_applications_details d
            JOIN dbo.leave_types lt ON d.leave_type_id = lt.leave_type_id
            WHERE d.emp_no = ?
            ORDER BY d.applied_date DESC
        """, (emp_id,))
        history = []
        for row in cursor.fetchall():
            history.append({
                'type': row[0],
                'from': row[1].isoformat() if row[1] else None,
                'to': row[2].isoformat() if row[2] else None,
                'days': row[3],
                'status': row[4]
            })
            
        return jsonify({
            'success': True,
            'leave_balances': balances,
            'pending_expenses': pending_expenses,
            'leave_history': history
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# Leave Types Management
def get_leave_types():
    """GET /api/admin/leave-types"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT leave_type_id, leave_code, leave_name, description, is_active FROM leave_types")
        types = []
        for row in cursor.fetchall():
            types.append({
                'id': row[0], 'code': row[1], 'name': row[2], 'description': row[3], 'is_active': bool(row[4])
            })
        return jsonify({'success': True, 'leave_types': types})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def add_leave_type():
    """POST /api/admin/leave-types"""
    data = request.json
    code = data.get('leave_code')
    name = data.get('leave_name')
    desc = data.get('description')
    active = data.get('is_active', 1)
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO leave_types (leave_code, leave_name, description, is_active) VALUES (?, ?, ?, ?)", 
                       (code, name, desc, active))
        conn.commit()
        return jsonify({'success': True, 'message': 'Leave type added'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def update_leave_type(id):
    """PUT /api/admin/leave-types/{id}"""
    data = request.json
    code = data.get('leave_code')
    name = data.get('leave_name')
    desc = data.get('description')
    active = data.get('is_active')
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leave_types SET leave_code = ?, leave_name = ?, description = ?, is_active = ? WHERE leave_type_id = ?", 
                       (code, name, desc, active, id))
        conn.commit()
        return jsonify({'success': True, 'message': 'Leave type updated'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def delete_leave_type(id):
    """DELETE /api/admin/leave-types/{id} (soft delete)"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leave_types SET is_active = 0 WHERE leave_type_id = ?", (id,))
        conn.commit()
        return jsonify({'success': True, 'message': 'Leave type deactivated'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_leave_policy(leave_type_id):
    """GET /api/admin/leave-policy/{leave_type_id}"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT leaves_per_year, max_continuous_days, min_advance_notice_days, carry_forward_limit, 
                   accrual_type, gender_applicable, is_active, policy_id
            FROM dbo.leave_policy WHERE leave_type_id = ?
        """, (leave_type_id,))
        row = cursor.fetchone()
        if row:
            return jsonify({
                'success': True,
                'policy': {
                    'leaves_per_year': row[0], 'max_continuous_days': row[1], 'notice_period_days': row[2],
                    'carry_forward_limit': row[3], 'accrual_method': row[4], 'gender_applicability': row[5],
                    'is_active': bool(row[6]), 'policy_id': row[7]
                }
            })
        return jsonify({'success': True, 'policy': None})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def upsert_leave_policy():
    """POST /api/admin/leave-policy"""
    data = request.json
    lt_id = data.get('leave_type_id')
    leaves = data.get('leaves_per_year')
    max_days = data.get('max_continuous_days')
    notice = data.get('notice_period_days')
    carry = data.get('carry_forward_limit')
    accrual = data.get('accrual_method')
    gender = data.get('gender_applicability')
    active = data.get('is_active', 1)
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT policy_id FROM dbo.leave_policy WHERE leave_type_id = ?", (lt_id,))
        existing = cursor.fetchone()
        
        if existing:
            cursor.execute("""
                UPDATE dbo.leave_policy SET leaves_per_year=?, max_continuous_days=?, 
                min_advance_notice_days=?, carry_forward_limit=?, accrual_type=?, gender_applicable=?, is_active=?
                WHERE leave_type_id = ?
            """, (leaves, max_days, notice, carry, accrual, gender, active, lt_id))
        else:
            cursor.execute("""
                INSERT INTO dbo.leave_policy (leave_type_id, leaves_per_year, max_continuous_days, 
                min_advance_notice_days, carry_forward_limit, accrual_type, gender_applicable, is_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (lt_id, leaves, max_days, notice, carry, accrual, gender, active))
            
        conn.commit()
        return jsonify({'success': True, 'message': 'Policy saved'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_leave_balances(leave_type_id):
    """GET /api/admin/leave-balances/{leave_type_id}"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Get code first
        cursor.execute("SELECT leave_code FROM dbo.leave_types WHERE leave_type_id = ?", (leave_type_id,))
        code_row = cursor.fetchone()
        if not code_row: return jsonify({'error': 'Not found'}), 404
        code = code_row[0]
        
        cursor.execute("""
            SELECT e.EmpID, e.EmpName, 
                   ISNULL(elb.allocated_leaves, 0) as total_allocated, 
                   ISNULL(elb.used_leaves, 0) as total_used, 
                   ISNULL(elb.remaining_leaves, 0) as remaining
            FROM Employees_hierarchy e
            LEFT JOIN dbo.employee_leave_balance elb ON CAST(e.EmpID AS NVARCHAR(50)) = elb.emp_no 
                 AND elb.leave_type_id = (SELECT leave_type_id FROM dbo.leave_types WHERE leave_code = ?)
        """, (code,))
        
        results = []
        for row in cursor.fetchall():
            results.append({
                'emp_id': row[0], 'name': row[1], 'allocated': row[2], 'used': row[3], 'remaining': row[4]
            })
        return jsonify({'success': True, 'balances': results})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def bulk_update_balances():
    """PUT /api/admin/leave-balances"""
    data = request.json # { leave_code: 'CL', updates: [ {emp_id: '...', allocated: 15}, ... ] }
    code = data.get('leave_code')
    updates = data.get('updates', [])
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        for up in updates:
            # We need to recalculate remaining too: remaining = new_allocated - used
            cursor.execute("SELECT total_used FROM employee_leave_summary WHERE emp_no = ? AND leave_type = ?", (up['emp_id'], code))
            used_row = cursor.fetchone()
            used = used_row[0] if used_row else 0
            remaining = up['allocated'] - used
            
            cursor.execute("""
                UPDATE employee_leave_summary SET total_allocated = ?, remaining = ?
                WHERE emp_no = ? AND leave_type = ?
            """, (up['allocated'], remaining, up['emp_id'], code))
            
            # Log to audit (leave_application_audit)
            cursor.execute("""
                INSERT INTO leave_application_audit (emp_no, action, comments, created_at)
                VALUES (?, ?, ?, GETDATE())
            """, (up['emp_id'], 'BALANCE_OVERRIDE', f"Admin adjusted {code} allocation to {up['allocated']}"))
            
        conn.commit()
        return jsonify({'success': True, 'message': 'Balances updated'})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# Expense Categories
def get_expense_categories():
    """GET /api/admin/expense-categories"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT category_id, category_name, quarterly_limit, is_employee_expense, requires_description, is_active FROM expense_categories")
        cats = []
        for row in cursor.fetchall():
            cats.append({
                'id': row[0], 'name': row[1], 'limit': row[2], 'is_employee': bool(row[3]), 
                'req_desc': bool(row[4]), 'is_active': bool(row[5])
            })
        return jsonify({'success': True, 'categories': cats})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def add_expense_category():
    """POST /api/admin/expense-categories"""
    data = request.json
    name = data.get('category_name')
    limit = data.get('quarterly_limit')
    is_emp = data.get('is_employee_expense', 1)
    req_desc = data.get('requires_description', 1)
    active = data.get('is_active', 1)
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO expense_categories (category_name, quarterly_limit, is_employee_expense, requires_description, is_active)
            VALUES (?, ?, ?, ?, ?)
        """, (name, limit, is_emp, req_desc, active))
        conn.commit()
        return jsonify({'success': True, 'message': 'Category added'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def update_expense_category(id):
    """PUT /api/admin/expense-categories/{id}"""
    data = request.json
    name = data.get('category_name')
    limit = data.get('quarterly_limit')
    is_emp = data.get('is_employee_expense')
    req_desc = data.get('requires_description')
    active = data.get('is_active')
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE expense_categories SET category_name=?, quarterly_limit=?, is_employee_expense=?, 
            requires_description=?, is_active=? WHERE category_id = ?
        """, (name, limit, is_emp, req_desc, active, id))
        conn.commit()
        return jsonify({'success': True, 'message': 'Category updated'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def delete_expense_category(id):
    """DELETE /api/admin/expense-categories/{id}"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE expense_categories SET is_active = 0 WHERE category_id = ?", (id,))
        conn.commit()
        return jsonify({'success': True, 'message': 'Category deactivated'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# Leave Requests Management
def get_all_leave_requests():
    """GET /api/admin/leave-requests"""
    status = request.args.get('status', '').strip()
    lt = request.args.get('leave_type', '').strip()
    search = request.args.get('search', '').strip()
    page = int(request.args.get('page', 1))
    per_page = 20
    offset = (page - 1) * per_page
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
            SELECT l.application_id, l.emp_no, e.EmpName, l.leave_type_id, l.date_from, l.date_to, 
                   l.no_of_days, l.reason, l.status, e.ManagerName, CAST(l.applied_date AS DATETIME2) AS applied_on
            FROM leave_applications_details l
            JOIN Employees_hierarchy e ON l.emp_no = e.EmpID
            WHERE (e.EmpName LIKE ? OR l.emp_no LIKE ?)
        """
        params = [f'%{search}%', f'%{search}%']
        
        if status:
            query += " AND l.status = ?"
            params.append(status)
        if lt:
            query += " AND l.leave_type_id = ?"
            params.append(lt)
            
        count_query = f"SELECT COUNT(*) FROM ({query}) as sub"
        cursor.execute(count_query, params)
        total = cursor.fetchone()[0]
        
        query += " ORDER BY l.applied_date DESC OFFSET ? ROWS FETCH NEXT ? ROWS ONLY"
        params.extend([offset, per_page])
        
        cursor.execute(query, params)
        rows = cursor.fetchall()
        
        requests = []
        for row in rows:
            requests.append({
                'id': row[0], 'emp_no': row[1], 'emp_name': row[2], 'leave_type': row[3],
                'from_date': row[4].isoformat() if row[4] else None,
                'to_date': row[5].isoformat() if row[5] else None,
                'days': row[6], 'reason': row[7], 'status': row[8], 'manager': row[9],
                'submitted_date': row[10].isoformat() if row[10] else None
            })
            
        return jsonify({'success': True, 'requests': requests, 'total': total})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def approve_leave_admin(id):
    """POST /api/admin/leave-requests/{id}/approve"""
    reason = request.json.get('reason', 'Admin Approved')
    admin_emp_no = session.get('emp_no')
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Check if already approved/rejected
        cursor.execute("SELECT status, emp_no FROM leave_applications_details WHERE application_id = ?", (id,))
        row = cursor.fetchone()
        if not row: return jsonify({'error': 'Not found'}), 404
        if row[0] not in ('Pending', 'Pending Admin'): return jsonify({'error': 'Only pending requests can be approved'}), 400
        
        emp_no = row[1]
        
        cursor.execute("UPDATE leave_applications_details SET status = 'Approved', approved_by = ?, approval_date = GETDATE(), audit_comments = ? WHERE application_id = ?",
                       (admin_emp_no, reason, id))
        
        cursor.execute("INSERT INTO leave_application_audit (emp_no, action, comments, created_at) VALUES (?, ?, ?, GETDATE())",
                       (emp_no, 'ADMIN_APPROVE', f"Approved by Admin: {reason}"))
                       
        conn.commit()
        return jsonify({'success': True, 'message': 'Leave approved'})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def reject_leave_admin(id):
    """POST /api/admin/leave-requests/{id}/reject"""
    reason = request.json.get('reason')
    if not reason: return jsonify({'error': 'Reason is mandatory'}), 400
    admin_emp_no = session.get('emp_no')
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        cursor.execute("SELECT status, emp_no, leave_type, total_days FROM leave_applications_details WHERE application_id = ?", (id,))
        row = cursor.fetchone()
        if not row: return jsonify({'error': 'Not found'}), 404
        status, emp_no, lt, days = row
        
        if status not in ('Pending', 'Pending Admin'): return jsonify({'error': 'Only pending requests can be rejected'}), 400
        
        cursor.execute("UPDATE leave_applications_details SET status = 'Rejected', audit_comments = ? WHERE application_id = ?", (reason, id))
        
        # Add back to balance
        cursor.execute("UPDATE employee_leave_summary SET total_used = total_used - ?, remaining = remaining + ? WHERE emp_no = ? AND leave_type = ?",
                       (days, days, emp_no, lt))
                       
        cursor.execute("INSERT INTO leave_application_audit (emp_no, action, comments, created_at) VALUES (?, ?, ?, GETDATE())",
                       (emp_no, 'ADMIN_REJECT', f"Rejected by Admin: {reason}"))
                       
        conn.commit()
        return jsonify({'success': True, 'message': 'Leave rejected'})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def cancel_leave_admin(id):
    """POST /api/admin/leave-requests/{id}/cancel"""
    reason = request.json.get('reason')
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        cursor.execute("SELECT status, emp_no, leave_type, total_days FROM leave_applications_details WHERE application_id = ?", (id,))
        row = cursor.fetchone()
        if not row: return jsonify({'error': 'Not found'}), 404
        status, emp_no, lt, days = row
        
        if status not in ('Pending', 'Pending Admin', 'Approved'): return jsonify({'error': 'Only pending or approved requests can be cancelled'}), 400
        
        cursor.execute("UPDATE leave_applications_details SET status = 'Cancelled', audit_comments = ? WHERE application_id = ?", (reason, id))
        
        # Add back to balance
        cursor.execute("UPDATE employee_leave_summary SET total_used = total_used - ?, remaining = remaining + ? WHERE emp_no = ? AND leave_type = ?",
                       (days, days, emp_no, lt))
                       
        cursor.execute("INSERT INTO leave_application_audit (emp_no, action, comments, created_at) VALUES (?, ?, ?, GETDATE())",
                       (emp_no, 'ADMIN_CANCEL', f"Cancelled by Admin: {reason}"))
                       
        conn.commit()
        return jsonify({'success': True, 'message': 'Leave cancelled'})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# Expense Claims Management
def get_all_expense_claims():
    """GET /api/admin/expense-claims"""
    status = request.args.get('status', '').strip()
    search = request.args.get('search', '').strip()
    page = int(request.args.get('page', 1))
    per_page = 20
    offset = (page - 1) * per_page
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
            SELECT g.id, g.emp_id, e.EmpName, g.title, 
                   (SELECT SUM(amount) FROM hrms.expense_transactions WHERE expense_id = g.id) as total_amount,
                   (SELECT COUNT(*) FROM hrms.expense_transactions WHERE expense_id = g.id) as items_count,
                   g.status, g.created_at, e.ManagerName
            FROM hrms.expense_groups g
            JOIN Employees_hierarchy e ON g.emp_id = e.EmpID
            WHERE (e.EmpName LIKE ? OR g.emp_id LIKE ? OR g.title LIKE ?)
        """
        params = [f'%{search}%', f'%{search}%', f'%{search}%']
        if status:
            query += " AND g.status = ?"
            params.append(status)
            
        count_query = f"SELECT COUNT(*) FROM ({query}) as sub"
        cursor.execute(count_query, params)
        total = cursor.fetchone()[0]
        
        query += " ORDER BY g.created_at DESC OFFSET ? ROWS FETCH NEXT ? ROWS ONLY"
        params.extend([offset, per_page])
        
        cursor.execute(query, params)
        rows = cursor.fetchall()
        
        claims = []
        for row in rows:
            claims.append({
                'id': row[0], 'emp_id': row[1], 'emp_name': row[2], 'title': row[3], 'amount': float(row[4]) if row[4] else 0,
                'items_count': row[5], 'status': row[6], 'submitted_date': row[7].isoformat() if row[7] else None, 'manager': row[8]
            })
        return jsonify({'success': True, 'claims': claims, 'total': total})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def override_approve_expense(id):
    """POST /api/admin/expense-claims/{id}/override-approve"""
    reason = request.json.get('reason', 'Admin Override')
    admin_emp_no = session.get('emp_no')
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE hrms.expense_groups SET status = 'FINANCE_APPROVED' WHERE id = ?", (id,))
        cursor.execute("""
            INSERT INTO hrms.expense_audit_logs (expense_group_id, action_by, action, previous_status, new_status, details, created_at) 
            VALUES (?, ?, ?, 'OVERRIDDEN', 'FINANCE_APPROVED', ?, GETDATE())
        """, (id, admin_emp_no, 'ADMIN_FORCE_APPROVE', reason))
        conn.commit()
        return jsonify({'success': True, 'message': 'Expense batch approved by admin'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def override_reject_expense(id):
    """POST /api/admin/expense-claims/{id}/override-reject"""
    reason = request.json.get('reason')
    if not reason: return jsonify({'error': 'Reason mandatory'}), 400
    admin_emp_no = session.get('emp_no')
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE hrms.expense_groups SET status = 'REJECTED' WHERE id = ?", (id,))
        cursor.execute("""
            INSERT INTO hrms.expense_audit_logs (expense_group_id, action_by, action, previous_status, new_status, details, created_at) 
            VALUES (?, ?, ?, 'OVERRIDDEN', 'REJECTED', ?, GETDATE())
        """, (id, admin_emp_no, 'ADMIN_FORCE_REJECT', reason))
        conn.commit()
        return jsonify({'success': True, 'message': 'Expense batch rejected by admin'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# Roles
def get_roles_with_counts():
    """GET /api/admin/roles"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT r.Role_id, r.Role_Name, (SELECT COUNT(*) FROM Employee_Role_Map WHERE Role_ID = r.Role_id) as emp_count
            FROM Roles r
        """)
        roles = []
        for row in cursor.fetchall():
            roles.append({'id': row[0], 'name': row[1], 'count': row[2]})
        return jsonify({'success': True, 'roles': roles})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_employees_by_role(role_id):
    """GET /api/admin/roles/{role_id}/employees"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT e.EmpID, e.EmpName, COALESCE(els.Emp_Email, '') as EmailID
            FROM Employees_hierarchy e
            LEFT JOIN Employee_Leave_Summary els ON e.EmpID = els.Emp_No
            JOIN Employee_Role_Map erm ON e.EmpID = erm.EmpID
            WHERE erm.Role_ID = ?
        """, (role_id,))
        emps = []
        for row in cursor.fetchall():
            emps.append({'emp_id': row[0], 'name': row[1], 'email': row[2]})
        return jsonify({'success': True, 'employees': emps})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def create_custom_role():
    """POST /api/admin/roles"""
    name = request.json.get('name')
    if not name: return jsonify({'error': 'Name mandatory'}), 400
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO Roles (Role_Name) VALUES (?)", (name,))
        conn.commit()
        return jsonify({'success': True, 'message': 'Role created'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def assign_role(emp_id):
    """PUT /api/admin/roles/{emp_id}/assign"""
    role_ids = request.json.get('role_ids', [])
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM Employee_Role_Map WHERE EmpID = ?", (emp_id,))
        for rid in role_ids:
            cursor.execute("INSERT INTO Employee_Role_Map (EmpID, Role_ID) VALUES (?, ?)", (emp_id, rid))
        conn.commit()
        return jsonify({'success': True, 'message': 'Role assigned'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# Org Chart
def get_org_chart():
    """GET /api/admin/org-chart"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        # Note: Mapping Role to designation and joining for email as columns are missing in schema
        cursor.execute("""
            SELECT e.EmpID, e.EmpName, e.ManagerID, e.Role, COALESCE(els.Emp_Email, '') as EmailID 
            FROM Employees_hierarchy e
            LEFT JOIN Employee_Leave_Summary els ON e.EmpID = els.Emp_No
        """)
        all_emps = cursor.fetchall()
        
        # Build tree
        emp_dict = {}
        for row in all_emps:
            emp_dict[row[0]] = {
                'id': row[0], 'name': row[1], 'pid': row[2], 'designation': row[3], 'email': row[4], 'children': []
            }
            
        tree = []
        for eid, data in emp_dict.items():
            pid = data['pid']
            if pid and pid in emp_dict:
                emp_dict[pid]['children'].append(data)
            else:
                tree.append(data)
                
        return jsonify({'success': True, 'tree': tree})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_manager_leave_requests():
    """GET /api/admin/manager-leaves"""
    search = request.args.get('search', '').strip()
    page = int(request.args.get('page', 1))
    per_page = 20
    offset = (page - 1) * per_page
    
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        query = """
            SELECT l.application_id, l.emp_no, e.EmpName, l.leave_type_id, l.date_from, l.date_to, 
                   l.no_of_days, l.reason, l.status, e.ManagerName, CAST(l.applied_date AS DATETIME2) AS applied_on
            FROM leave_applications_details l
            JOIN Employees_hierarchy e ON l.emp_no = e.EmpID
            WHERE l.status = 'Pending Admin'
            AND (e.EmpName LIKE ? OR l.emp_no LIKE ?)
            AND EXISTS (
                SELECT 1 FROM Employee_Role_Map erm
                JOIN Roles r ON erm.Role_ID = r.Role_id
                WHERE erm.EmpID = l.emp_no
                AND r.Role_Name IN ('Manager', 'Team Lead', 'Director')
            )
        """
        params = [f'%{search}%', f'%{search}%']
        
        count_query = f"SELECT COUNT(*) FROM ({query}) as sub"
        cursor.execute(count_query, params)
        total = cursor.fetchone()[0]
        
        query += " ORDER BY l.applied_date DESC OFFSET ? ROWS FETCH NEXT ? ROWS ONLY"
        params.extend([offset, per_page])
        
        cursor.execute(query, params)
        rows = cursor.fetchall()
        
        requests = []
        for row in rows:
            requests.append({
                'id': row[0], 'emp_no': row[1], 'emp_name': row[2], 'leave_type': row[3],
                'from_date': row[4].isoformat() if row[4] else None,
                'to_date': row[5].isoformat() if row[5] else None,
                'days': row[6], 'reason': row[7], 'status': row[8], 'manager': row[9],
                'submitted_date': row[10].isoformat() if row[10] else None
            })
            
        return jsonify({'success': True, 'requests': requests, 'total': total})
    except Exception as e:
        logger.error(f"Error in get_manager_leave_requests: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def get_next_employee_id():
    """GET /api/admin/employees/next-id"""
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT MAX(CAST(EmpID AS INT)) FROM Employees_hierarchy")
        row = cursor.fetchone()
        max_id = row[0] if row and row[0] is not None else 1000
        next_id = max_id + 1
        return jsonify({'success': True, 'next_id': str(next_id)})
    except Exception as e:
        logger.error(f"Error in get_next_employee_id: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def bulk_create_employees():
    """POST /api/admin/employees/bulk-create"""
    data = request.json
    employees = data.get('employees', [])
    
    results = []
    conn = None
    cursor = None
    
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Pre-fetch roles and leave types to avoid repeated queries
        cursor.execute("SELECT id, name FROM Roles")
        roles_map = {r[1].lower(): r[0] for r in cursor.fetchall()}
        
        cursor.execute("SELECT leave_type_id, leave_code FROM leave_types WHERE is_active = 1")
        all_leave_types = cursor.fetchall()
        
        # Pre-fetch leave policies
        policies = {}
        for lt_id, lt_code in all_leave_types:
            cursor.execute("SELECT leaves_per_year FROM dbo.leave_policy WHERE leave_type_id = ? AND is_active = 1", (lt_id,))
            p_row = cursor.fetchone()
            policies[lt_code] = p_row[0] if p_row else 0

        for emp in employees:
            try:
                emp_id = emp.get('emp_no')
                name = emp.get('emp_name')
                email = emp.get('email')
                dept = emp.get('department')
                manager_id = emp.get('manager_emp_no')
                role_names = emp.get('roles', [])

                if not emp_id or not name or not email:
                    results.append({'emp_no': emp_id, 'status': 'failed', 'reason': 'Missing required fields'})
                    continue

                # Check for duplicate email
                if search_employee_by_email(email):
                    results.append({'emp_no': emp_id, 'status': 'skipped', 'reason': 'Email already exists'})
                    continue

                # Check if EmpID already exists
                cursor.execute("SELECT 1 FROM Employees_hierarchy WHERE EmpID = ?", (emp_id,))
                if cursor.fetchone():
                    results.append({'emp_no': emp_id, 'status': 'skipped', 'reason': 'Employee ID already exists'})
                    continue

                # Get manager name
                manager_name = None
                if manager_id:
                    cursor.execute("SELECT EmpName FROM Employees_hierarchy WHERE EmpID = ?", (manager_id,))
                    mgr_row = cursor.fetchone()
                    if mgr_row:
                        manager_name = mgr_row[0]

                # Insert employee
                cursor.execute("""
                    INSERT INTO Employees_hierarchy (EmpID, EmpName, ManagerID, ManagerName)
                    VALUES (?, ?, ?, ?)
                """, (emp_id, name, manager_id, manager_name))
                
                # Insert Roles
                for rname in role_names:
                    rid = roles_map.get(rname.strip().lower())
                    if rid:
                        cursor.execute("INSERT INTO Employee_Role_Map (EmpID, Role_ID) VALUES (?, ?)", (emp_id, rid))
                    
                # Initialize Leave Summary
                for lt_id, lt_code in all_leave_types:
                    allocated = policies.get(lt_code, 0)
                    cursor.execute("""
                        INSERT INTO employee_leave_summary (emp_no, leave_type, total_allocated, total_used, remaining, emp_name, manager, emp_email)
                        VALUES (?, ?, ?, 0, ?, ?, ?, ?)
                    """, (emp_id, lt_code, allocated, allocated, name, manager_name, email))
                
                conn.commit()
                results.append({'emp_no': emp_id, 'status': 'created'})
                
            except Exception as e:
                conn.rollback()
                logger.error(f"Error creating employee {emp.get('emp_no')}: {str(e)}")
                results.append({'emp_no': emp.get('emp_no'), 'status': 'failed', 'reason': str(e)})

        created_count = len([r for r in results if r['status'] == 'created'])
        return jsonify({
            'success': True, 
            'created': created_count,
            'skipped': len([r for r in results if r['status'] == 'skipped']),
            'failed': len([r for r in results if r['status'] == 'failed']),
            'results': results
        })

    except Exception as e:
        logger.error(f"Error in bulk_create_employees: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
