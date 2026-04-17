from flask import Flask, render_template, render_template_string, request, jsonify, session, redirect, url_for
from flask_cors import CORS
from flask_socketio import SocketIO, join_room, leave_room, emit
from dotenv import load_dotenv
load_dotenv()
from assistant import Multi_agent_Conversation, get_employee_leave_form_data
from employee_details import employee_details_bp
from expense_claims import expenses_bp
from adaptive_cards import get_card_update
from db_connection import (
    save_chat_history, get_chat_history, get_last_n_chats_for_context, 
    delete_all_chat_history, delete_chat_by_id, search_employee_by_no_and_name,
    search_employee_by_email, initialize_new_employee_records,
    get_employee_leave_summary, get_leave_history,
    submit_leave_application, send_leave_application_email,
    get_leave_application_by_token, update_leave_application_status, send_leave_status_email,
    send_approval_rejection_email,
    get_employee_email_by_emp_no,
    save_agent_trail, get_agent_trail_by_chat_id,
    update_session_name, delete_session, get_or_create_session,
    get_user_sessions, get_session_chats,  # ← were missing, caused NameError
    # Project Mgmt functions
    get_all_projects_admin, add_new_project, update_project_admin,
    get_employees_for_allocation, get_project_allocations_admin,
    assign_employee_to_project_admin, remove_employee_from_project_admin,
    get_user_roles_admin,
    # Notification functions
    get_employee_notifications, mark_leave_notification_read,
    get_holidays,
    # Timesheet functions
    get_timesheet_employee_info, get_employee_projects, get_holidays_list,
    get_monthly_timesheet, get_day_timesheet, submit_timesheet_entries, get_viewable_employees,
    get_leave_types_list, get_manager_info_for_employee, submit_leave_application_v2,
)
from timesheet_queries import get_timesheet_summary
import os
from datetime import datetime, timedelta
import uuid
from functools import wraps


# Helper function to parse dates flexibly
def parse_date(date_str):
    """
    Parse date from multiple formats: YYYY-MM-DD, DD-MM-YYYY, DD/MM/YYYY, or ISO format
    Returns datetime object or raises ValueError
    """
    if not date_str:
        raise ValueError("Date string is empty")
    
    date_str = str(date_str).strip()
    
    # Try YYYY-MM-DD first (ISO format)
    try:
        return datetime.strptime(date_str, '%Y-%m-%d')
    except ValueError:
        pass
    
    # Try DD-MM-YYYY
    try:
        return datetime.strptime(date_str, '%d-%m-%Y')
    except ValueError:
        pass
    
    # Try DD/MM/YYYY
    try:
        return datetime.strptime(date_str, '%d/%m/%Y')
    except ValueError:
        pass
    
    # Try MM/DD/YYYY (US format)
    try:
        return datetime.strptime(date_str, '%m/%d/%Y')
    except ValueError:
        pass
    
    raise ValueError(f"Unable to parse date: {date_str}. Please use format: YYYY-MM-DD")

from routes.hr_routes import hr_bp
from routes.expense_routes import expense_bp as expense_bp_new
from routes.leave_routes import leave_bp as leave_bp_new
from routes.admin_routes import admin_bp

app = Flask(__name__)
app.secret_key = 'datasturdy_employee_assistant_secret_key_2026'

# Register NEW modular blueprints
app.register_blueprint(hr_bp)
app.register_blueprint(expense_bp_new)
app.register_blueprint(leave_bp_new)
app.register_blueprint(admin_bp)

# Register OLD blueprints (KEEP for now to avoid breaking UI until fully migrated)
app.register_blueprint(employee_details_bp)
app.register_blueprint(expenses_bp)
# SESSION COOKIE CONFIG
# IMPORTANT: SESSION_COOKIE_SECURE must be False in development (HTTP).
# Setting it True blocks the cookie on plain HTTP (localhost), which breaks login.
# In production (HTTPS), set FLASK_ENV=production or SESSION_COOKIE_SECURE=True via env var.
is_production = os.environ.get('FLASK_ENV', 'development') == 'production'
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = is_production  # False in dev (HTTP), True in prod (HTTPS)
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=8)

# Enable CORS for Next.js frontend - configurable via CORS_ORIGINS env var
cors_origins = os.environ.get("CORS_ORIGINS", "http://localhost:3000").split(",")
CORS(app, origins=cors_origins, supports_credentials=True, allow_headers=["Content-Type", "Cookie"], expose_headers=["Set-Cookie"])

# ==================== WEBSOCKET (Socket.IO) ====================
# async_mode='threading' works with Flask dev server and uWSGI without eventlet/gevent
socketio = SocketIO(
    app,
    cors_allowed_origins=cors_origins,
    async_mode='threading',
    logger=False,
    engineio_logger=False
)

# Store active chats in memory (or use database)
active_chats = {}


# Login required decorator
def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'emp_no' not in session or 'emp_name' not in session:
            return jsonify({'error': 'Not logged in', 'redirect': '/login'}), 401
        return f(*args, **kwargs)
    return decorated_function


# Project Management Role Check Decorator
def project_mgmt_role_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        emp_no = session.get('emp_no')
        if not emp_no:
            return jsonify({'error': 'Not logged in'}), 401
        
        roles = get_user_roles_admin(emp_no)
        allowed_roles = {'Director', 'Manager', 'Admin'}
        if not any(role in allowed_roles for role in roles):
            return jsonify({'error': 'Unauthorized: Project Management access requires Director, Manager, or Admin role'}), 403
            
        return f(*args, **kwargs)
    return decorated_function


# Admin Role Check Decorator (for User Management)
def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        emp_no = session.get('emp_no')
        if not emp_no:
            return jsonify({'error': 'Not logged in'}), 401
        
        roles = get_user_roles_admin(emp_no)
        allowed_roles = {'Admin', 'Manager'}
        if not any(role in allowed_roles for role in roles):
            return jsonify({'error': 'Unauthorized: Admin or Manager role required'}), 403
            
        return f(*args, **kwargs)
    return decorated_function


# Global error handler to return JSON for all unhandled exceptions
@app.errorhandler(Exception)
def handle_exception(error):
    """Catch-all error handler to return JSON instead of HTML"""
    import traceback
    print(f"[ERROR] Unhandled exception: {str(error)}")
    traceback.print_exc()
    return jsonify({
        'success': False,
        'error': str(error) or 'Internal server error'
    }), 500


# Error handler for 404 Not Found
@app.errorhandler(404)
def handle_not_found(error):
    return jsonify({
        'success': False,
        'error': 'Endpoint not found'
    }), 404


# Error handler for 405 Method Not Allowed
@app.errorhandler(405)
def handle_method_not_allowed(error):
    return jsonify({
        'success': False,
        'error': 'Method not allowed'
    }), 405


# REMOVED OLD ROUTES - Frontend is now Next.js on http://localhost:3000
# Users should access the app at localhost:3000, not localhost:5000
# Flask only provides backend API endpoints


# ==================== SOCKET.IO EVENT HANDLERS ====================

@socketio.on('connect')
def on_connect():
    """Socket.IO client connected"""
    print(f"[WS] Client connected: {request.sid}")


@socketio.on('disconnect')
def on_disconnect():
    """Socket.IO client disconnected"""
    print(f"[WS] Client disconnected: {request.sid}")


@socketio.on('join')
def on_join(data):
    """
    Frontend emits 'join' with { emp_no: '...' } right after connecting.
    The server places the socket into a private room keyed by emp_no so
    only that employee receives their notifications.
    """
    emp_no = data.get('emp_no') if isinstance(data, dict) else None
    if emp_no:
        join_room(emp_no)
        print(f"[WS] {request.sid} joined room: {emp_no}")
        emit('joined', {'room': emp_no, 'status': 'ok'})
    else:
        print(f"[WS] join attempted without emp_no by {request.sid}")



@app.route('/api/login', methods=['POST'])
def azure_login():
    data = request.get_json(force=True, silent=True)
    if not data:
        print(f"[AZURE LOGIN] ERROR: No JSON body received. Content-Type: {request.content_type}, Body: {request.get_data(as_text=True)[:200]}")
        return jsonify({'success': False, 'error': 'Request body must be valid JSON'}), 400

    print(f"[AZURE LOGIN] Received fields: {list(data.keys())}")

    email = (data.get('email') or data.get('username') or data.get('mail') or data.get('userPrincipalName') or '').strip()
    name  = (data.get('name') or data.get('displayName') or '').strip()

    if not email:
        print(f"[AZURE LOGIN] ERROR: No email found. Received keys: {list(data.keys())}")
        return jsonify({'success': False, 'error': 'Email is required. Send as email, username, or mail field.'}), 400

    print(f"[AZURE LOGIN] Login for email: {email}, name: {name}")

    try:
        employee = search_employee_by_email(email)

        if employee:
            emp_no   = employee['emp_no']
            emp_name = employee['emp_name']
            print(f"[AZURE LOGIN] Found in DB: emp_no={emp_no}, emp_name={emp_name}")
        else:
            emp_no   = email.split('@')[0] if '@' in email else email
            emp_name = name if name else emp_no
            print(f"[AZURE LOGIN] Not in DB, fallback: emp_no={emp_no}, emp_name={emp_name}")

        try:
            roles = get_user_roles_admin(emp_no)
            session['roles'] = roles
        except Exception as e:
            print(f"Error fetching roles for {emp_no}: {e}")
            session['roles'] = ['EMPLOYEE']

        session.permanent        = True
        session['emp_no']        = emp_no
        session['emp_name']      = emp_name
        session['email']         = email
        session['auth_method']   = 'azure_ad'

        log_login_audit(emp_no, emp_name, email, 'azure_ad', request.remote_addr, request.user_agent.string)

        print(f"[AZURE LOGIN] Success! emp_no: {emp_no}, roles: {session['roles']}")

        return jsonify({
            'success':  True,
            'message':  f"Welcome, {emp_name}!",
            'emp_no':   emp_no,
            'emp_name': emp_name,
            'email':    email,
            'roles':    session['roles']
        })

    except Exception as e:
        print(f"[AZURE LOGIN] Error: {str(e)}")
        return jsonify({'success': False, 'error': 'Login failed. Please try again.'}), 500


@app.route('/api/dev-login', methods=['POST'])
def dev_login():
    """Bypass Azure AD login for development testing"""
    # 1. Security check: Only in development
    if not (app.debug or os.environ.get('FLASK_ENV') == 'development'):
        return jsonify({'success': False, 'error': 'Dev login is only available in development environment'}), 403

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({'success': False, 'error': 'Request body must be valid JSON'}), 400

    emp_no_or_email = (data.get('emp_no') or data.get('email') or '').strip()
    if not emp_no_or_email:
        return jsonify({'success': False, 'error': 'Employee number or email is required'}), 400

    print(f"[DEV LOGIN] Attempting login for: {emp_no_or_email}")

    try:
        # 2. Lookup employee
        employee = None
        
        # If it looks like an email, use search_employee_by_email
        if '@' in emp_no_or_email:
            employee_data = search_employee_by_email(emp_no_or_email)
            if employee_data:
                employee = {
                    'emp_no': employee_data['emp_no'],
                    'emp_name': employee_data['emp_name'],
                    'email': employee_data['emp_email']
                }
        else:
            # Otherwise, use direct DB query
            from db_connection import get_connection
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT TOP 1 emp_no, emp_name, COALESCE(emp_email, '') 
                FROM employee_leave_summary 
                WHERE emp_no = ?
            """, (emp_no_or_email,))
            row = cursor.fetchone()
            if row:
                employee = {
                    'emp_no': row[0],
                    'emp_name': row[1],
                    'email': row[2] or f"{row[0]}@datasturdy.com"
                }
            cursor.close()
            conn.close()

        if not employee:
            return jsonify({'success': False, 'error': f'Employee "{emp_no_or_email}" not found in database'}), 404

        emp_no = employee['emp_no']
        emp_name = employee['emp_name']
        email = employee['email']

        # 3. Get roles
        try:
            roles = get_user_roles_admin(emp_no)
        except Exception as e:
            print(f"[DEV LOGIN] Error fetching roles: {e}")
            roles = ['EMPLOYEE']

        # 4. Set Session
        session.permanent = True
        session['emp_no'] = emp_no
        session['emp_name'] = emp_name
        session['email'] = email
        session['roles'] = roles
        session['auth_method'] = 'dev'

        print(f"[DEV LOGIN] Success! Logged in as: {emp_no} ({emp_name})")

        return jsonify({
            'success': True,
            'message': f"Dev Login Successful: Welcome, {emp_name}!",
            'emp_no': emp_no,
            'emp_name': emp_name,
            'email': email,
            'roles': roles
        })

    except Exception as e:
        print(f"[DEV LOGIN] EXCEPTION: {str(e)}")
        return jsonify({'success': False, 'error': f'Internal Error: {str(e)}'}), 500


def log_login_audit(emp_no, emp_name, email, auth_method, ip_address, user_agent):
    try:
        from db_connection import get_connection
        conn   = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO login_audit (emp_no, emp_name, email, auth_method, ip_address, user_agent, login_time)
            VALUES (?, ?, ?, ?, ?, ?, GETDATE())
        """, (emp_no, emp_name, email, auth_method, ip_address, user_agent[:500] if user_agent else None))
        conn.commit()
        print(f"[LOGIN AUDIT] Logged: {emp_no} via {auth_method}")
    except Exception as e:
        print(f"[LOGIN AUDIT] Error: {str(e)}")
    finally:
        try:
            cursor.close()
            conn.close()
        except:
            pass


@app.route('/api/logout', methods=['POST'])
def logout():
    session.clear()
    return jsonify({'success': True, 'message': 'Logged out successfully'})


@app.route('/api/dashboard')
@login_required
def dashboard():
    """Redirect hint to Next.js dashboard (HTML templates removed)."""
    return jsonify({'message': 'Use the Next.js frontend at http://localhost:3000'}), 200


@app.route('/api/user-info')
@login_required
def user_info():
    """Get current logged-in user info including gender and roles.
    Gracefully handles new employees who don't yet have DB records.
    """
    emp_no = session.get('emp_no')
    emp_name = session.get('emp_name')

    # Fetch gender from database (may be absent for new employees)
    gender = 'Male'  # Default
    try:
        summary = get_employee_leave_summary(emp_no)
        if summary and 'gender' in summary:
            gender = summary.get('gender', 'Male')
    except Exception as e:
        print(f"Error fetching gender: {e}")

    # Fetch roles — new employees may have no role mapping yet
    try:
        roles = get_user_roles_admin(emp_no)
    except Exception as e:
        print(f"Error fetching roles for {emp_no}: {e}")
        roles = []

    return jsonify({
        'emp_no': emp_no,
        'emp_name': emp_name,
        'email': session.get('email'),
        'gender': gender,
        'roles': roles
    })


@app.route('/api/ask', methods=['POST'])
@login_required
def ask():
    """Process user query and return response"""
    try:
        data = request.json
        user_query = data.get('query', '').strip()
        chat_id = data.get('chat_id')
        section = data.get('section', 'auto')  # Get section: policy, certification, leave, or auto
        session_id = data.get('session_id')  # Optional - get existing session or create new
        
        if not user_query:
            return jsonify({'error': 'Empty query'}), 400
        
        # Get employee info from session
        emp_no = session.get('emp_no')
        emp_name = session.get('emp_name')
        
        # Handle session - use provided session_id or get/create one
        is_new_session = False
        if session_id:
            # Use the provided session_id
            current_session_id = session_id
        else:
            # Auto-generate session name from query (truncated)
            auto_name = user_query[:50] + '...' if len(user_query) > 50 else user_query
            # Get or create a session (will reuse recent session if within 30 mins)
            current_session_id = get_or_create_session(emp_no, auto_name)
            is_new_session = True
        
        # Check if this is a leave application request (for auto-form opening)
        apply_keywords = ['apply', 'applied', 'applying', 'apply for', 'want', 'need', 'take', 'grant', 'request', 'requiring']
        leave_context_keywords = ['leave', 'holiday', 'off', 'cl', 'sl', 'el', 'oh', 'ml', 'pl', 'casual', 'sick', 'earned', 'maternity', 'paternity', 'vacation']
        
        # Allow if section is 'leave' OR if apply keywords + leave context keywords match
        query_lower = user_query.lower()
        has_apply_keyword = any(keyword in query_lower for keyword in apply_keywords)
        has_leave_context = section == 'leave' or any(f' {kw} ' in f' {query_lower} ' or query_lower.startswith(f'{kw} ') or query_lower.endswith(f' {kw}') for kw in leave_context_keywords)
        is_leave_apply_request = has_apply_keyword and has_leave_context
        
        # Get previous context for this specific employee
        context = get_last_n_chats_for_context(limit=3, emp_no=emp_no)
        
        # Enhance query with employee info, section context, and previous context
        employee_info = f"Employee Number: {emp_no}\nEmployee Name: {emp_name}"
        
        # Add section-specific context
        section_context = ""
        if section == 'policy':
            section_context = "\nContext: User is asking about Company Policies & Procedures. Route this to the Policy Expert Agent."
        elif section == 'certification':
            section_context = "\nContext: User is asking about Employee Certifications. Route this to the Certification Specialist Agent."
        elif section == 'leave':
            section_context = "\nContext: User is asking about Leave Management, Leave Balance, Leave Status, or Leave Applications. Route this to the Leave Management Agent."
        
        if context:
            enhanced_query = f"{employee_info}{section_context}\n\n{context}\nCurrent Question: {user_query}"
        else:
            enhanced_query = f"{employee_info}{section_context}\n\nCurrent Question: {user_query}"
        
        print(f"[ASK ENDPOINT] Section: {section}, Session: {current_session_id}, Query: {user_query[:60]}...")
        
        # Always let the Intent Agent classify — do not forward frontend section
        response, process_flow = Multi_agent_Conversation(enhanced_query, section='auto')
        
        # Save chat history to database with emp_no, session_id and get chat_id
        chat_id = save_chat_history(user_query, response, emp_no=emp_no, session_id=current_session_id)
        
        # Save agent trail if chat was saved successfully
        if chat_id and process_flow:
            save_agent_trail(chat_id, emp_no, process_flow)
        
        # If it's a leave application request, extract details and prepare form data
        is_leave_form = False
        form_data = None
        if is_leave_apply_request:
            print(f"[ASK ENDPOINT] Leave application detected, extracting form data: {user_query}")
            
            # ── Check if the agent's response indicates leave should NOT be applied ──
            # If the agent says it's a holiday, weekend, already applied, etc.
            # we should NOT show the leave form popup.
            response_lower = response.lower() if response else ''
            rejection_signals = [
                # Holiday / company holiday
                'company holiday', 'public holiday', 'national holiday', 'gazetted holiday',
                'is a holiday', 'falls on a holiday', 'coincides with', 'holiday list',
                'is unnecessary', 'no need to apply', 'not required to apply',
                'not necessary to apply', 'need not apply',
                # Weekend
                'saturday', 'sunday', 'weekend', 'non-working day', 'non working day',
                'is a weekly off', 'weekly off',
                # Already applied / duplicate
                'already applied', 'already submitted', 'already requested',
                'duplicate', 'existing leave', 'overlapping leave',
                'already have a leave', 'already on leave',
                # Insufficient balance
                'insufficient', 'not enough', 'no balance', 'zero balance',
                'exceeded', 'exhaust', 'negative balance',
                # Past dates
                'past date', 'already passed', 'cannot apply for past',
                'date has passed', 'in the past',
                # General refusal / cannot apply
                'cannot apply', 'unable to apply', 'not eligible',
                'not allowed', 'leave cannot be', 'cannot be applied',
                'restricted', 'blocked',
            ]
            
            agent_rejects_leave = any(signal in response_lower for signal in rejection_signals)
            
            if agent_rejects_leave:
                print(f"[ASK ENDPOINT] Agent response indicates leave not applicable — suppressing form popup")
                # Keep is_leave_form = False, just show the agent's text response
            else:
                leave_data = extract_leave_details_from_query(user_query)
                if leave_data:
                    emp_form_data = get_employee_leave_form_data(emp_no)
                    if emp_form_data.get('success'):
                        is_leave_form = True
                        form_data = {
                            'emp_no': emp_form_data['emp_no'],
                            'emp_name': emp_form_data['emp_name'],
                            'manager': emp_form_data['manager'],
                            'leave_balance': emp_form_data['leave_balance'],
                            'leave_types': emp_form_data['leave_types'],
                            'extracted_leave_type': leave_data.get('leave_type'),
                            'extracted_date_from': leave_data.get('date_from'),
                            'extracted_date_to': leave_data.get('date_to'),
                            'extracted_reason': leave_data.get('reason'),
                        }
        
        return jsonify({
            'response': response,
            'process_flow': process_flow,
            'chat_id': chat_id,
            'session_id': current_session_id,
            'is_new_session': is_new_session,
            'success': True,
            'emp_no': emp_no,
            'emp_name': emp_name,
            'section': section,
            'is_leave_form': is_leave_form,
            'form_data': form_data
        })
    
    except Exception as e:
        print(f"Error in /ask: {str(e)}")
        return jsonify({
            'error': str(e),
            'response': f'An error occurred: {str(e)}',
            'process_flow': [],
            'success': False
        }), 500


def extract_leave_details_from_query(query):
    """Extract leave details from user query like 'apply SL on 29th jan 2026' OR 'apply CL tomorrow'"""
    import re
    from datetime import datetime, timedelta
    
    query_lower = query.lower()
    leave_data = {}
    
    # Leave type mapping
    leave_types = {
        'cl': 'CL', 'casual': 'CL',
        'sl': 'SL', 'sick': 'SL',
        'el': 'EL', 'earned': 'EL',
        'oh': 'OH', 'optional': 'OH',
        'ml': 'ML', 'maternity': 'ML',
        'pl': 'PL_PAT', 'paternity': 'PL_PAT'
    }
    
    # Try to find leave type
    for key, value in leave_types.items():
        if key in query_lower:
            leave_data['leave_type'] = value
            break
    
    # ============== RELATIVE DATE HANDLING ⭐ NEW ==============
    relative_date_patterns = {
        r'\btomorrow\b': 1,
        r'\bday\s+after\s+tomorrow\b': 2,
        r'\btoday\b': 0,
        r'\bin\s+(\d+)\s+days?\b': None,  # Special handling
    }
    
    relative_matched = False
    today = datetime.now().date()
    
    # Check for simple relative dates
    for pattern, days in relative_date_patterns.items():
        if days is not None and re.search(pattern, query_lower):
            target_date = today + timedelta(days=days)
            leave_data['date_from'] = target_date.strftime('%Y-%m-%d')
            leave_data['date_to'] = target_date.strftime('%Y-%m-%d')
            relative_matched = True
            break
    
    # Check for "in N days" pattern
    if not relative_matched:
        in_match = re.search(r'in\s+(\d+)\s+days?', query_lower)
        if in_match:
            num_days = int(in_match.group(1))
            target_date = today + timedelta(days=num_days)
            leave_data['date_from'] = target_date.strftime('%Y-%m-%d')
            leave_data['date_to'] = target_date.strftime('%Y-%m-%d')
            relative_matched = True
    
    # Check for day names like "next Monday", "this Friday"
    if not relative_matched:
        day_names = {
            'monday': 0, 'tuesday': 1, 'wednesday': 2, 'thursday': 3,
            'friday': 4, 'saturday': 5, 'sunday': 6
        }
        
        for day_name, day_num in day_names.items():
            if f'next {day_name}' in query_lower:
                days_ahead = day_num - today.weekday()
                if days_ahead <= 0:
                    days_ahead += 7
                target_date = today + timedelta(days=days_ahead)
                leave_data['date_from'] = target_date.strftime('%Y-%m-%d')
                leave_data['date_to'] = target_date.strftime('%Y-%m-%d')
                relative_matched = True
                break
            elif f'this {day_name}' in query_lower:
                days_ahead = day_num - today.weekday()
                if days_ahead < 0:
                    days_ahead += 7
                target_date = today + timedelta(days=days_ahead)
                leave_data['date_from'] = target_date.strftime('%Y-%m-%d')
                leave_data['date_to'] = target_date.strftime('%Y-%m-%d')
                relative_matched = True
                break
    
    # ============== ABSOLUTE DATE HANDLING (Original) ==============
    if not relative_matched:
        # Month name mapping
        months = {
            'jan': 'January', 'january': 'January',
            'feb': 'February', 'february': 'February',
            'mar': 'March', 'march': 'March',
            'apr': 'April', 'april': 'April',
            'may': 'May',
            'jun': 'June', 'june': 'June',
            'jul': 'July', 'july': 'July',
            'aug': 'August', 'august': 'August',
            'sep': 'September', 'september': 'September',
            'oct': 'October', 'october': 'October',
            'nov': 'November', 'november': 'November',
            'dec': 'December', 'december': 'December'
        }
        
        # Try to extract "15th and 16th February" pattern
        multi_date_pattern = r'(\d{1,2})(?:st|nd|rd|th)?\s+(?:and|&)\s+(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)\s*(\d{4})?'
        multi_matches = re.findall(multi_date_pattern, query_lower)
        
        if multi_matches:
            for d1, d2, month, year in multi_matches:
                if not year: year = str(today.year)
                full_month = months.get(month, month.capitalize())
                try:
                    date_from = datetime.strptime(f"{d1} {full_month} {year}", '%d %B %Y').strftime('%Y-%m-%d')
                    date_to = datetime.strptime(f"{d2} {full_month} {year}", '%d %B %Y').strftime('%Y-%m-%d')
                    leave_data['date_from'] = date_from
                    leave_data['date_to'] = date_to
                    relative_matched = True # Matched absolute dates
                except ValueError:
                     # Try short month
                     try:
                        date_from = datetime.strptime(f"{d1} {month} {year}", '%d %b %Y').strftime('%Y-%m-%d')
                        date_to = datetime.strptime(f"{d2} {month} {year}", '%d %b %Y').strftime('%Y-%m-%d')
                        leave_data['date_from'] = date_from
                        leave_data['date_to'] = date_to
                        relative_matched = True
                     except: pass

        if not relative_matched:
            # Try to extract dates like "29th jan 2026" or "29 jan 2026"
            # Pattern: day (with or without ordinal) + month name + year
            date_pattern = r'(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)\s*(\d{4})?'
            matches = re.findall(date_pattern, query_lower)
            
            if matches:
                 # Sort matches by date to ensure from/to order if multiple dates found
                 valid_dates = []
                 for day, month, year in matches:
                    if not year: year = str(today.year)
                    full_month = months.get(month, month.capitalize())
                    try:
                        dt = datetime.strptime(f"{day} {full_month} {year}", '%d %B %Y')
                        valid_dates.append(dt)
                    except ValueError:
                        try:
                            dt = datetime.strptime(f"{day} {month} {year}", '%d %b %Y')
                            valid_dates.append(dt)
                        except: pass
                 
                 if valid_dates:
                     valid_dates.sort()
                     leave_data['date_from'] = valid_dates[0].strftime('%Y-%m-%d')
                     leave_data['date_to'] = valid_dates[-1].strftime('%Y-%m-%d')
    
    # Try to extract reason
    reason_keywords = ['for', 'due to', 'because', 'reason']
    for keyword in reason_keywords:
        if keyword in query_lower:
            idx = query_lower.find(keyword)
            reason = query[idx + len(keyword):].strip()
            if reason and len(reason) > 2:
                leave_data['reason'] = reason
                break
    
    return leave_data if leave_data else None


@app.route('/api/history', methods=['GET'])
@login_required
def history():
    """Get chat history"""
    try:
        limit = request.args.get('limit', default=20, type=int)
        chat_history = get_chat_history(limit=limit, emp_no=session.get('emp_no'))
        
        # Format history for frontend
        formatted_history = []
        for chat in chat_history:
            formatted_history.append({
                'chat_id': chat['chat_id'],
                'question': chat['question'],
                'response': chat['response'],
                'created_at': chat['created_at'].isoformat() if hasattr(chat['created_at'], 'isoformat') else str(chat['created_at'])
            })
        
        return jsonify({'history': formatted_history, 'success': True})
    
    except Exception as e:
        print(f"Error in /history: {str(e)}")
        return jsonify({
            'history': [],
            'error': str(e),
            'success': False
        }), 500


@app.route('/api/clear-all', methods=['POST'])
@login_required
def clear_all():
    """Clear all chat history"""
    try:
        success = delete_all_chat_history()
        return jsonify({'success': success})
    
    except Exception as e:
        print(f"Error in /clear-all: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/api/delete-chat/<chat_id>', methods=['DELETE'])
@login_required
def delete_chat(chat_id):
    """Delete a specific chat"""
    try:
        success = delete_chat_by_id(chat_id)
        return jsonify({'success': success})
    
    except Exception as e:
        print(f"Error in /delete-chat: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/api/agent-trail/<chat_id>', methods=['GET'])
@login_required
def get_agent_trail(chat_id):
    """Get agent trail for a specific chat"""
    try:
        trail_data = get_agent_trail_by_chat_id(int(chat_id))
        
        if trail_data:
            return jsonify({
                'success': True,
                'data': {
                    'chat_id': trail_data['chat_id'],
                    'emp_no': trail_data['emp_no'],
                    'agent_trail': trail_data['agent_trail'],
                    'created_at': trail_data['created_at'].isoformat() if hasattr(trail_data['created_at'], 'isoformat') else str(trail_data['created_at'])
                }
            })
        else:
            return jsonify({
                'success': False,
                'error': 'Agent trail not found for this chat'
            }), 404
    
    except Exception as e:
        print(f"Error in /agent-trail: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


# ==================== SESSION MANAGEMENT ENDPOINTS ====================

@app.route('/api/sessions', methods=['GET'])
@login_required
def list_sessions():
    """Get all chat sessions for the logged-in user"""
    try:
        emp_no = session.get('emp_no')
        limit = request.args.get('limit', default=20, type=int)
        
        sessions = get_user_sessions(emp_no, limit=limit)
        
        # Format dates for JSON response
        formatted_sessions = []
        for s in sessions:
            formatted_sessions.append({
                'session_id': s['session_id'],
                'session_name': s['session_name'],
                'preview': s['preview'],
                'created_at': s['created_at'].isoformat() if hasattr(s['created_at'], 'isoformat') else str(s['created_at']),
                'updated_at': s['updated_at'].isoformat() if hasattr(s['updated_at'], 'isoformat') else str(s['updated_at'])
            })
        
        return jsonify({
            'success': True,
            'sessions': formatted_sessions
        })
    
    except Exception as e:
        print(f"Error in GET /sessions: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/api/sessions', methods=['POST'])
@login_required
def create_session():
    """Create a new chat session"""
    try:
        emp_no = session.get('emp_no')
        data = request.json or {}
        session_name = data.get('name', 'New Chat')
        
        new_session_id = create_chat_session(emp_no, session_name)
        
        if new_session_id:
            return jsonify({
                'success': True,
                'session_id': new_session_id,
                'session_name': session_name
            })
        else:
            return jsonify({
                'success': False,
                'error': 'Failed to create session'
            }), 500
    
    except Exception as e:
        print(f"Error in POST /sessions: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/api/sessions/<int:session_id>', methods=['PUT'])
@login_required
def rename_session(session_id):
    """Rename a chat session"""
    try:
        data = request.json or {}
        new_name = data.get('name', '').strip()
        
        if not new_name:
            return jsonify({
                'success': False,
                'error': 'Session name is required'
            }), 400
        
        success = update_session_name(session_id, new_name)
        
        return jsonify({
            'success': success,
            'session_id': session_id,
            'session_name': new_name
        })
    
    except Exception as e:
        print(f"Error in PUT /sessions: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/api/sessions/<int:session_id>', methods=['DELETE'])
@login_required
def remove_session(session_id):
    """Delete a chat session"""
    try:
        success = delete_session(session_id)
        
        return jsonify({
            'success': success,
            'session_id': session_id
        })
    
    except Exception as e:
        print(f"Error in DELETE /sessions: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/api/sessions/<int:session_id>/chats', methods=['GET'])
@login_required
def get_chats_in_session(session_id):
    """Get all chats within a specific session"""
    try:
        chats = get_session_chats(session_id)
        
        # Format dates for JSON response
        formatted_chats = []
        for chat in chats:
            formatted_chats.append({
                'chat_id': chat['chat_id'],
                'question': chat['question'],
                'response': chat['response'],
                'created_at': chat['created_at'].isoformat() if hasattr(chat['created_at'], 'isoformat') else str(chat['created_at'])
            })
        
        return jsonify({
            'success': True,
            'chats': formatted_chats,
            'session_id': session_id
        })
    
    except Exception as e:
        print(f"Error in GET /sessions/{session_id}/chats: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


# ==================== LEAVE APPLICATION ENDPOINTS ====================

@app.route('/api/holidays', methods=['GET'])
def get_holidays_endpoint():
    """Get all company and optional holidays from the DB.
    
    Optional query param: ?type=company  or  ?type=optional
    Returns both lists by default.
    """
    try:
        holiday_type = request.args.get('type')  # 'company', 'optional', or None
        company, optional = get_holidays(holiday_type if holiday_type in ('company', 'optional') else None)

        def _as_list(d, h_type):
            return [
                {'date': date_str, 'name': info['name'], 'day': info.get('day', ''), 'type': h_type}
                for date_str, info in sorted(d.items())
            ]

        if holiday_type == 'company':
            holidays = _as_list(company, 'company')
        elif holiday_type == 'optional':
            holidays = _as_list(optional, 'optional')
        else:
            holidays = _as_list(company, 'company') + _as_list(optional, 'optional')
            holidays.sort(key=lambda h: h['date'])

        return jsonify({
            'success': True,
            'holidays': holidays,
            'company_count': len(company),
            'optional_count': len(optional)
        })

    except Exception as e:
        print(f"[HOLIDAYS] Error: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/api/get-leave-summary/<emp_no>', methods=['GET'])
@login_required
def get_leave_summary(emp_no):
    """Get leave balance summary for an employee"""
    try:
        # Verify the employee is requesting their own data (normalize types)
        if str(session.get('emp_no', '')) != str(emp_no):
            return jsonify({'error': 'Unauthorized'}), 403

        summary = get_employee_leave_summary(emp_no)

        # NEW: Return empty summary for new employees instead of 404
        if not summary:
            return jsonify({
                'success': True,
                'data': {
                    'emp_no': str(emp_no),
                    'emp_name': session.get('emp_name', ''),
                    'manager': '',
                    'remaining': {},
                    'allocated': {},
                    'consumed': {},
                    'leave_names': {},
                    'is_new_employee': True,
                }
            })

        return jsonify({'success': True, 'data': summary})

    except Exception as e:
        print(f"Error in /get-leave-summary: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/api/my-leave-history', methods=['GET'])
@login_required
def my_leave_history():
    """
    GET /api/my-leave-history
    Fetches leave application history for the logged-in employee
    directly from leave_applications_details table. Most recent first.
    """
    try:
        from db_connection import get_connection
        emp_no = session.get('emp_no')
        if not emp_no:
            return jsonify({'success': False, 'error': 'Not logged in'}), 401

        conn = get_connection()
        cursor = conn.cursor()

        query = """
        SELECT 
            la.application_id,
            lt.leave_name,
            la.date_from,
            la.date_to,
            la.no_of_days,
            la.reason,
            la.status,
            CONVERT(VARCHAR(10), la.applied_date, 120) AS applied_on,
            ISNULL(la.action_by, '') AS actioned_by,
            ISNULL(la.approval_comments, '') AS comments,
            la.half_day_flag,
            la.session AS day_session
        FROM leave_applications_details la
        JOIN leave_types lt ON la.leave_type_id = lt.leave_type_id
        WHERE la.emp_no = ?
        ORDER BY la.applied_date DESC
        """
        cursor.execute(query, (emp_no,))
        rows = cursor.fetchall()
        cursor.close()
        conn.close()

        STATUS_MAP = {
            'Pending Manager Approval': 'Pending',
            'Applied': 'Pending',
            'Pending': 'Pending',
        }

        history = []
        for row in rows:
            raw_status = row[6] or ''
            history.append({
                'application_id': row[0],
                'leave_type':     row[1],
                'date_from':      str(row[2]) if row[2] else None,
                'date_to':        str(row[3]) if row[3] else None,
                'num_days':       float(row[4]) if row[4] is not None else 0,
                'reason':         row[5] or '',
                'status':         STATUS_MAP.get(raw_status, raw_status),
                'applied_on':     row[7],
                'actioned_by':    row[8] or None,
                'comments':       row[9] or None,
            })

        return jsonify({'success': True, 'history': history})

    except Exception as e:
        print(f"[MY-LEAVE-HISTORY] Error: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== MANAGER LEAVE APPROVAL ENDPOINTS ====================

@app.route('/api/leave/team-requests', methods=['GET'])
@login_required
def get_team_leave_requests():
    """
    GET /api/leave/team-requests
    Returns leave requests from all direct reports of the logged-in manager.
    Uses Employees_hierarchy to identify reporting employees.
    Status filter via ?status=Pending (default) or ?status=all
    """
    try:
        from db_connection import get_connection
        manager_emp_no = session.get('emp_no')
        if not manager_emp_no:
            return jsonify({'success': False, 'error': 'Not logged in'}), 401

        status_filter = request.args.get('status', 'Pending')  # 'Pending' or 'all'

        conn = get_connection()
        cursor = conn.cursor()

        # Get all direct reports of this manager
        cursor.execute(
            "SELECT EmpID FROM Employees_hierarchy WHERE ManagerID = ?",
            (manager_emp_no,)
        )
        report_rows = cursor.fetchall()
        report_ids = [str(r[0]) for r in report_rows]

        if not report_ids:
            cursor.close()
            conn.close()
            return jsonify({'success': True, 'requests': []})

        placeholders = ', '.join(['?' for _ in report_ids])

        if status_filter == 'all':
            status_clause = ""
            params = report_ids
        else:
            # Show Pending Manager Approval / Applied / Pending statuses
            status_clause = "AND la.status IN ('Pending Manager Approval', 'Applied', 'Pending')"
            params = report_ids

        query = f"""
        SELECT
            la.application_id,
            la.emp_no,
            ISNULL(eh.EmpName, '') AS emp_name,
            lt.leave_name AS leave_type,
            la.date_from,
            la.date_to,
            la.no_of_days,
            la.reason,
            CONVERT(VARCHAR(10), la.applied_date, 120) AS applied_on,
            la.status,
            ISNULL(la.approval_comments, '') AS comments,
            ISNULL(la.action_by, '') AS actioned_by
        FROM leave_applications_details la
        JOIN leave_types lt ON la.leave_type_id = lt.leave_type_id
        LEFT JOIN Employees_hierarchy eh ON la.emp_no = eh.EmpID
        WHERE la.emp_no IN ({placeholders})
        {status_clause}
        ORDER BY la.applied_date DESC
        """
        cursor.execute(query, params)
        rows = cursor.fetchall()
        cursor.close()
        conn.close()

        STATUS_DISPLAY = {
            'Pending Manager Approval': 'Pending',
            'Applied': 'Pending',
            'Pending': 'Pending',
        }

        requests_list = []
        for row in rows:
            raw_status = row[9] or ''
            requests_list.append({
                'application_id': row[0],
                'emp_no':         str(row[1]),
                'emp_name':       row[2] or 'Unknown',
                'leave_type':     row[3] or '',
                'date_from':      str(row[4]) if row[4] else None,
                'date_to':        str(row[5]) if row[5] else None,
                'num_days':       float(row[6]) if row[6] is not None else 0,
                'reason':         row[7] or '',
                'applied_on':     row[8],
                'status':         STATUS_DISPLAY.get(raw_status, raw_status),
                'comments':       row[10] or '',
                'actioned_by':    row[11] or '',
            })

        return jsonify({'success': True, 'requests': requests_list})

    except Exception as e:
        print(f"[TEAM-LEAVE-REQUESTS] Error: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/leave/manager-action', methods=['POST'])
@login_required
def manager_leave_action():
    """
    POST /api/leave/manager-action
    Body: { application_id, action: "Approved"|"Rejected", comments (optional) }
    Manager approves or rejects a leave request from a reporting employee.
    Verifies the application belongs to one of the manager's direct reports.
    Updates leave_applications_details and (if Approved) employee_leave_balance.
    Sends email notification to the employee (non-fatal if it fails).
    """
    try:
        from db_connection import get_connection
        manager_emp_no = session.get('emp_no')
        manager_name   = session.get('emp_name', 'Manager')
        if not manager_emp_no:
            return jsonify({'success': False, 'error': 'Not logged in'}), 401

        data           = request.json or {}
        application_id = data.get('application_id')
        action         = data.get('action', '').strip()   # "Approved" or "Rejected"
        comments       = data.get('comments', '').strip() or None

        if not application_id or action not in ('Approved', 'Rejected'):
            return jsonify({'success': False, 'error': 'application_id and action (Approved/Rejected) are required'}), 400

        conn   = get_connection()
        cursor = conn.cursor()

        # Verify the application belongs to one of this manager's direct reports
        cursor.execute(
            "SELECT EmpID FROM Employees_hierarchy WHERE ManagerID = ?",
            (manager_emp_no,)
        )
        report_rows = cursor.fetchall()
        report_ids = {str(r[0]) for r in report_rows}

        cursor.execute(
            """SELECT application_id, emp_no, leave_type_id, date_from, date_to,
                      no_of_days, status
               FROM leave_applications_details WHERE application_id = ?""",
            (application_id,)
        )
        app_row = cursor.fetchone()
        if not app_row:
            cursor.close()
            conn.close()
            return jsonify({'success': False, 'error': 'Leave application not found'}), 404

        app_emp_no = str(app_row[1])
        if app_emp_no not in report_ids:
            cursor.close()
            conn.close()
            return jsonify({'success': False, 'error': 'Unauthorized: this employee does not report to you'}), 403

        current_status = app_row[6] or ''
        if current_status in ('Approved', 'Rejected'):
            cursor.close()
            conn.close()
            return jsonify({'success': False, 'error': f'Application is already {current_status}'}), 400

        leave_type_id = app_row[2]
        date_from     = str(app_row[3]) if app_row[3] else ''
        date_to       = str(app_row[4]) if app_row[4] else ''
        num_days      = float(app_row[5]) if app_row[5] is not None else 0
        # Fetch employee name from Employees_hierarchy for the email
        _cur_name = conn.cursor()
        _cur_name.execute("SELECT EmpName FROM Employees_hierarchy WHERE EmpID = ?", (app_emp_no,))
        _name_row = _cur_name.fetchone()
        emp_name = _name_row[0] if _name_row else app_emp_no
        _cur_name.close()

        # Both Approved and Rejected share the same columns: action_by, action_date, approval_comments
        cursor.execute(
            """UPDATE leave_applications_details
               SET status = ?, action_by = ?, action_date = GETDATE(),
                   approval_comments = ?, updated_date = GETDATE()
               WHERE application_id = ?""",
            (action, manager_name, comments, application_id)
        )
        # If Approved, also deduct from leave balance
        if action == 'Approved' and num_days > 0:
            cursor.execute(
                """UPDATE employee_leave_balance
                   SET used_leaves = ISNULL(used_leaves, 0) + ?
                   WHERE emp_no = ? AND leave_type_id = ?""",
                (num_days, app_emp_no, leave_type_id)
            )

        conn.commit()
        cursor.close()
        conn.close()

        # WebSocket notification to employee (non-fatal)
        try:
            socketio.emit('notification', {
                'type':       'leave_update',
                'status':     action,
                'date_from':  date_from,
                'date_to':    date_to,
                'actioned_by': manager_name,
                'comments':   comments,
                'is_read':    False
            }, room=app_emp_no)
        except Exception as ws_err:
            print(f"[MANAGER-LEAVE-ACTION] WS push failed (non-fatal): {ws_err}")

        # Email notification to employee (non-fatal)
        try:
            emp_email = get_employee_email_by_emp_no(app_emp_no)
            if emp_email:
                # Get leave type name for the email
                from db_connection import get_connection as _gc
                _conn = _gc()
                _cur  = _conn.cursor()
                _cur.execute("SELECT leave_name FROM leave_types WHERE leave_type_id = ?", (leave_type_id,))
                _row = _cur.fetchone()
                leave_type_name = _row[0] if _row else str(leave_type_id)
                _cur.close()
                _conn.close()

                send_approval_rejection_email(
                    emp_name=emp_name,
                    emp_no=app_emp_no,
                    employee_email=emp_email,
                    manager_name=manager_name,
                    manager_email=None,
                    leave_type=leave_type_name,
                    date_from=date_from,
                    date_to=date_to,
                    status=action,
                    comments=comments
                )
        except Exception as email_err:
            print(f"[MANAGER-LEAVE-ACTION] Email failed (non-fatal): {email_err}")

        return jsonify({
            'success': True,
            'message': f'Leave application {action.lower()} successfully'
        })

    except Exception as e:
        print(f"[MANAGER-LEAVE-ACTION] Error: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/dashboard/<emp_no>', methods=['GET'])
@login_required
def get_dashboard_data(emp_no):
    """
    GET /api/dashboard/<emp_no>

    Returns everything the employee dashboard needs in a single call:
      - Employee info (name, manager)
      - leave_balance  : remaining leave days per type
      - leave_allocated: total allocated days per type
      - leave_history  : full history (all statuses), most-recent first
      - upcoming_leaves: future/ongoing leaves that are not Rejected or Cancelled
      - pending_count  : number of applications still awaiting manager action
    """
    try:
        # Only allow employees to see their own dashboard
        # Note: URL params are always strings; session may store int or str — normalise both
        if str(session.get('emp_no', '')) != str(emp_no):
            return jsonify({'error': 'Unauthorized'}), 403

        from datetime import date as _date

        # --- 1. Leave balance / allocated totals -----------------------
        summary = get_employee_leave_summary(emp_no)

        # NEW: For new employees not yet in employee_leave_summary, initialize.
        if not summary:
            print(f"[DASHBOARD] No summary found for {emp_no}, initializing default records...")
            emp_name = session.get('emp_name', str(emp_no))
            emp_email = session.get('email', '')
            # If no email in session, try to get it from AD name if it looks like email
            if not emp_email and '@' in emp_name:
                emp_email = emp_name
            
            # Initialize default records
            success = initialize_new_employee_records(emp_no, emp_name, emp_email)
            
            if success:
                # Try fetching summary again
                summary = get_employee_leave_summary(emp_no)
            
            # If still no summary (initialization failed or no leave types), return empty state
            if not summary:
                print(f"[DASHBOARD] Initialization failed or incomplete for {emp_no}")
                return jsonify({
                    'success': True,
                    'data': {
                        'emp_no':          str(emp_no),
                        'emp_name':        emp_name,
                        'manager':         '',
                        'leave_balance':   {},
                        'leave_allocated': {},
                        'leave_names':     {},
                        'leave_history':   [],
                        'upcoming_leaves': [],
                        'pending_count':   0,
                        'is_new_employee': True,  # still flag as new if we couldn't get balances
                    }
                })

        # --- 2. Full leave application history -------------------------
        history = get_leave_history(emp_no)

        # --- 3. Derive upcoming & pending from the history list --------
        today_str = _date.today().isoformat()   # 'YYYY-MM-DD'

        upcoming_leaves = [
            r for r in history
            if r['date_from'] and r['date_from'] >= today_str
            and r['status'] not in ('Rejected', 'Cancelled')
        ]

        pending_count = sum(
            1 for r in history if r['status'] == 'Pending'
        )

        return jsonify({
            'success': True,
            'data': {
                'emp_no':          summary['emp_no'],
                'emp_name':        summary['emp_name'],
                'manager':         summary['manager'],
                'leave_balance':   summary['remaining'],
                'leave_allocated': summary['allocated'],
                'leave_names':     summary.get('leave_names', {}),
                'leave_history':   history,
                'upcoming_leaves': upcoming_leaves,
                'pending_count':   pending_count,
                'is_new_employee': False,
            }
        })

    except Exception as e:
        print(f"Error in /api/dashboard/{emp_no}: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/prefill-leave-form/<emp_no>', methods=['GET'])
@login_required
def prefill_leave_form(emp_no):
    """Get structured leave form data for pre-filling form fields
    
    Returns employee details, leave balance, and leave type options
    that can be used to pre-populate a leave application form.
    User can view and edit this information before final submission.
    """
    try:
        # Verify the employee is requesting their own data
        if session.get('emp_no') != emp_no:
            return jsonify({'error': 'Unauthorized'}), 403
        
        print(f"[PREFILL FORM] Fetching form data for employee {emp_no}")
        
        # Get structured form data from assistant module
        form_data = get_employee_leave_form_data(emp_no)
        
        if form_data.get('success'):
            print(f"[PREFILL FORM] Successfully retrieved form data for {form_data.get('emp_name')}")
            return jsonify({
                'success': True,
                'form_data': {
                    'emp_no': form_data['emp_no'],
                    'emp_name': form_data['emp_name'],
                    'manager': form_data['manager'],
                    'leave_balance': form_data['leave_balance'],
                    'consumed': form_data['consumed'],
                    'annual_allocation': form_data['annual_allocation'],
                    'leave_types': form_data['leave_types'],
                    'summary': f"Hi {form_data['emp_name']}, you have:\n" + 
                              "\n".join([
                                  f"• {lt['name']}: {lt['available']} days remaining (Allocated: {lt['allocated']}, Consumed: {form_data['consumed'].get(lt['code'], 0)})"
                                  for lt in form_data['leave_types']
                              ]) + "\n\nYou can now fill in your leave details below and review before submitting:"
                }
            })
        else:
            print(f"[PREFILL FORM] Failed to retrieve form data: {form_data.get('error')}")
            return jsonify({
                'success': False,
                'error': form_data.get('error', 'Unable to fetch form data')
            }), 404
    
    except Exception as e:
        print(f"[PREFILL FORM] Error: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/api/review-leave-application', methods=['POST'])
@login_required
def review_leave_application():
    """Review leave application details before final submission
    
    This endpoint allows users to review all leave application details
    (dates, type, reason, leave balance impact) before final submission.
    """
    try:
        data = request.json
        emp_no = session.get('emp_no')
        emp_name = session.get('emp_name')
        
        # Get form data
        leave_type = data.get('leave_type')
        date_from = data.get('date_from')
        date_to = data.get('date_to')
        reason = data.get('reason')
        
        print(f"[REVIEW LEAVE] Reviewing application for {emp_name}: type={leave_type}, from={date_from}, to={date_to}")
        
        # Validate required fields
        if not all([leave_type, date_from, date_to, reason]):
            return jsonify({
                'success': False,
                'error': 'All fields are required to review'
            }), 400
        
        # Get employee summary
        summary = get_employee_leave_summary(emp_no)
        if not summary:
            return jsonify({
                'success': False,
                'error': 'Employee not found'
            }), 404
        
        # Calculate number of days
        try:
            start = parse_date(date_from)
            end = parse_date(date_to)
            # Convert back to YYYY-MM-DD format for consistency
            date_from = start.strftime('%Y-%m-%d')
            date_to = end.strftime('%Y-%m-%d')
        except ValueError as ve:
            print(f"[REVIEW LEAVE] Date parsing error: {str(ve)}")
            return jsonify({
                'success': False,
                'error': f'Invalid date format: {str(ve)}'
            }), 400
        
        # Validate date range
        if end < start:
            print(f"[REVIEW LEAVE] Invalid date range: date_to ({date_to}) is before date_from ({date_from})")
            return jsonify({
                'success': False,
                'error': 'End date cannot be before start date.'
            }), 400
        
        num_days = (end - start).days + 1
        
        if num_days <= 0:
            return jsonify({
                'success': False,
                'error': 'Invalid date range. You must apply for at least 1 day of leave.'
            }), 400
        
        # Get current leave balance for this type
        remaining_leaves = summary['remaining']
        current_balance = remaining_leaves.get(leave_type, 0)
        balance_after = current_balance - num_days
        
        # Map leave type to readable name
        LEAVE_TYPE_NAMES = {
            'CL': 'Casual Leave',
            'SL': 'Sick Leave',
            'EL': 'Earned Leave',
            'OH': 'Optional Holiday',
            'ML': 'Maternity Leave',
            'PL_PAT': 'Paternity Leave',
            'PL': 'Paternity Leave'
        }
        
        leave_type_name = LEAVE_TYPE_NAMES.get(leave_type, leave_type)
        
        # Build review data
        review_summary = f"""
LEAVE APPLICATION REVIEW
{'='*60}

Employee Details:
  Name: {emp_name}
  ID: {emp_no}
  Manager: {summary['manager']}

Leave Request Details:
  Leave Type: {leave_type_name}
  From Date: {date_from}
  To Date: {date_to}
  Number of Days: {num_days}
  Reason: {reason}

Leave Balance Impact:
  Current {leave_type_name} Balance: {current_balance} days
  Days Requested: {num_days} days
  Balance After Approval: {balance_after} days {'⚠️  (Insufficient balance!)' if balance_after < 0 else '✓'}

Review this information carefully. You can go back to edit any details.
Once submitted, your manager will be notified for approval.
"""
        
        print(f"[REVIEW LEAVE] Review prepared successfully. Balance impact: {current_balance} -> {balance_after}")
        
        return jsonify({
            'success': True,
            'review_summary': review_summary.strip(),
            'details': {
                'emp_name': emp_name,
                'emp_no': emp_no,
                'manager': summary['manager'],
                'leave_type': leave_type,
                'leave_type_name': leave_type_name,
                'date_from': date_from,
                'date_to': date_to,
                'num_days': num_days,
                'reason': reason,
                'current_balance': current_balance,
                'balance_after': balance_after,
                'has_sufficient_balance': balance_after >= 0
            }
        })
    
    except Exception as e:
        print(f"[REVIEW LEAVE] Error: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/api/apply-leave', methods=['POST'])
@login_required
def apply_leave():
    """Submit a leave application"""
    try:
        data = request.json
        
        emp_no = session.get('emp_no')
        emp_name = session.get('emp_name')
        
        print(f"[APPLY LEAVE] emp_no={emp_no}, emp_name={emp_name}")
        
        # Get form data
        leave_type = data.get('leave_type')
        date_from = data.get('date_from')
        date_to = data.get('date_to')
        reason = data.get('reason')
        
        print(f"[APPLY LEAVE] Form data: leave_type={leave_type}, date_from={date_from}, date_to={date_to}, reason={reason}")
        
        if not all([leave_type, date_from, date_to, reason]):
            print(f"[APPLY LEAVE] Missing required fields")
            return jsonify({
                'success': False,
                'error': 'All fields are required'
            }), 400
        
        # Get employee summary WITH email
        summary = get_employee_leave_summary(emp_no)
        print(f"[APPLY LEAVE] Employee summary: {summary}")
        
        if not summary:
            print(f"[APPLY LEAVE] Employee not found")
            return jsonify({
                'success': False,
                'error': 'Employee not found'
            }), 404
        
        manager = summary['manager']
        remaining_leaves = summary['remaining']
        
        # Calculate number of days - use flexible date parser
        try:
            start = parse_date(date_from)
            end = parse_date(date_to)
            # Convert to YYYY-MM-DD format for database
            date_from_formatted = start.strftime('%Y-%m-%d')
            date_to_formatted = end.strftime('%Y-%m-%d')
            print(f"[APPLY LEAVE] Raw dates from request: from={date_from}, to={date_to}")
            print(f"[APPLY LEAVE] Parsed dates: start={start}, end={end}")
            print(f"[APPLY LEAVE] Comparison: end ({end}) < start ({start}) = {end < start}")
            date_from = date_from_formatted
            date_to = date_to_formatted
            print(f"[APPLY LEAVE] Dates parsed successfully: from={date_from}, to={date_to}")
        except ValueError as ve:
            print(f"[APPLY LEAVE] Date parsing error: {str(ve)}")
            return jsonify({
                'success': False,
                'error': f'Invalid date format: {str(ve)}'
            }), 400
        
        # Validate that end date is not before start date
        if end < start:
            print(f"[APPLY LEAVE] Invalid date range: end_date ({date_to}) is before start_date ({date_from})")
            print(f"[APPLY LEAVE] Date objects comparison: {end} < {start} = True")
            return jsonify({
                'success': False,
                'error': 'End date cannot be before start date. Please check your dates.'
            }), 400
        
        num_days = (end - start).days + 1
        
        # Validate that at least 1 day is requested
        if num_days <= 0:
            print(f"[APPLY LEAVE] Invalid number of days: {num_days}")
            return jsonify({
                'success': False,
                'error': 'Invalid date range. You must apply for at least 1 day of leave.'
            }), 400
        
        print(f"[APPLY LEAVE] Calculated days: {num_days}, manager: {manager}")
        
        # VALIDATE leave application with Leave Management Agent BEFORE submitting
        print(f"[APPLY LEAVE] Sending to Leave Agent for validation...")
        validation_query = f"""VALIDATE LEAVE APPLICATION for employee {emp_no} ({emp_name}):
        
Leave Type: {leave_type}
From Date: {date_from}
To Date: {date_to}
Number of Days: {num_days}
Reason: {reason}

VALIDATION RULES TO CHECK:
1. CL (Casual Leave): Max 2 continuous days only (reject if more)
2. SL (Sick Leave): Only same day or next day allowed (reject if retroactive beyond 1 day)
3. Gender Check: ML/PL_PAT only for correct gender
4. Sufficient Balance: Check if employee has {num_days} days of {leave_type} available

CONTEXT:
Current Date: {datetime.now().strftime('%Y-%m-%d')}

Employee's remaining balance: {remaining_leaves}

RESPOND EXACTLY in this format:
VALIDATION_RESULT: [APPROVED or REJECTED]
REASON: [brief reason if rejected, or "All checks passed" if approved]

If REJECTED, the reason must match exactly one of the validation rules above."""

        # Call agent for validation
        validation_response, _ = Multi_agent_Conversation(validation_query, section='leave')
        print(f"[APPLY LEAVE] Agent validation response: {validation_response}")
        
        # Check if validation was approved
        if "VALIDATION_RESULT: APPROVED" not in validation_response.upper() and "APPROVED" not in validation_response.upper():
            print(f"[APPLY LEAVE] Validation REJECTED by agent")
            return jsonify({
                'success': False,
                'error': validation_response,
                'validation_failed': True
            }), 400
        
        print(f"[APPLY LEAVE] Validation APPROVED by agent, proceeding with submission...")
        
        # Get email_html if provided from frontend
        email_html = data.get('email_html')
        print(f"[APPLY LEAVE] Custom email HTML provided: {'Yes' if email_html else 'No'}")

        # Submit leave application only if validation passed
        app_result = submit_leave_application(
            emp_no, emp_name, manager, leave_type,
            date_from, date_to, num_days, reason, remaining_leaves,
            email_html=email_html
        )
        
        print(f"[APPLY LEAVE] Application result: {app_result}")
        
        if app_result:
            # Get employee's email for dynamic sender (SCALABLE SOLUTION)
            emp_email_result = search_employee_by_no_and_name(emp_no, emp_name)
            employee_email = emp_email_result.get('emp_email') if emp_email_result else None
            
            print(f"[APPLY LEAVE] Preparing email for {app_result['manager_email']}")
            
            # Get access_token from request if available (for Microsoft Graph API email sending)
            access_token = data.get('access_token', '')
            print(f"[APPLY LEAVE] Access token {'provided' if access_token else 'not provided - will use SMTP fallback'}")
            
            print(f"[APPLY LEAVE] Employee email for sender: {employee_email}")
            
            # Generate email with approval token - CC Sikharendu by default (CC_EMAIL is configured in db_connection.py)
            email_result = send_leave_application_email(
                app_result['application_id'],
                emp_name, emp_no, manager,
                app_result['manager_email'],
                leave_type, date_from, date_to, reason,
                remaining_leaves,
                app_result['approval_token'],
                access_token=access_token,  # Pass access token for Graph API
                email_html=email_html,
                employee_email=employee_email  # Use employee's work email as display From
            )
            
            print(f"[APPLY LEAVE] Email result: {email_result}")
            
            if email_result and email_result.get('success'):
                print(f"[APPLY LEAVE] Success! Application ID: {app_result['application_id']}")
                print(f"[APPLY LEAVE] Outlook link generated for manager: {email_result.get('manager_email')}")
                
                # Map leave type to readable name
                LEAVE_TYPE_NAMES = {
                    'CL': 'Casual Leave',
                    'SL': 'Sick Leave',
                    'EL': 'Earned Leave',
                    'OH': 'Optional Holiday',
                    'ML': 'Maternity Leave',
                    'PL_PAT': 'Paternity Leave',
                    'PL': 'Paternity Leave'
                }
                leave_type_name = LEAVE_TYPE_NAMES.get(leave_type, leave_type)
                
                # Build submission summary
                submission_summary = f"""LEAVE APPLICATION SUBMITTED SUCCESSFULLY!

Application ID: {app_result['application_id']}
Status: {app_result['status']}

Your Leave Request:
  Leave Type: {leave_type_name}
  From Date: {date_from}
  To Date: {date_to}
  Number of Days: {num_days}
  Reason: {reason}

Updated Leave Balance:
  CL (Casual Leave): {remaining_leaves.get('CL', 0)} days remaining
  SL (Sick Leave): {remaining_leaves.get('SL', 0)} days remaining
  EL (Earned Leave): {remaining_leaves.get('EL', 0)} days remaining
  OH (Optional Holiday): {remaining_leaves.get('OH', 0)} days remaining
  ML (Maternity Leave): {remaining_leaves.get('ML', 0)} days remaining
  PL (Paternity Leave): {remaining_leaves.get('PL_PAT', 0)} days remaining

Next Steps:
  • Your manager ({manager}) will be notified
  • An approval email has been sent to: {app_result['manager_email']}
  • You will receive an email once your request is approved or rejected
  • Expected Response Time: 1-2 business days

Need to cancel or modify? Contact your HR team.
"""
                
                return jsonify({
                    'success': True,
                    'message': f'Leave application submitted! Manager {manager} will be notified.',
                    'submission_summary': submission_summary,
                    'application_id': app_result['application_id'],
                    'outlook_link': email_result.get('outlook_link'),
                    'subject': email_result.get('subject'),
                    'manager_email': email_result.get('manager_email'),
                    'sender_email': email_result.get('sender_email'),
                    'updated_balance': remaining_leaves
                })
            else:
                print(f"[APPLY LEAVE] Email preparation failed: {email_result.get('error') if email_result else 'Unknown error'}")
                return jsonify({
                    'success': False,
                    'error': 'Failed to prepare email'
                }), 500
        else:
            print(f"[APPLY LEAVE] Application submission failed")
            return jsonify({
                'success': False,
                'error': 'Failed to submit leave application'
            }), 500
    
    except Exception as e:
        print(f"[APPLY LEAVE] Exception: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': 'server_error',
            'message': f'An error occurred: {str(e)}'
        }), 500

@app.route('/api/health', methods=['GET'])
def health():
    """Health check endpoint"""
    return jsonify({'status': 'healthy', 'service': 'DataSturdy Employee Assistant'})



@app.route('/api/approve-leave/<int:app_id>/<token>', methods=['GET'])
def approve_leave_api(app_id, token):
    """Manager approves leave application - Returns JSON for Next.js frontend"""
    try:
        # Get application details and validate token
        app_data = get_leave_application_by_token(app_id, token)
        
        if not app_data:
            return jsonify({
                'success': False,
                'error': 'invalid_token',
                'message': 'Invalid or expired token. Please contact HR.'
            }), 404
        
        # Check if already processed (prevent double-action)
        current_status = app_data.get('status', '')
        if current_status == 'Approved':
            return jsonify({
                'success': False,
                'error': 'already_approved',
                'message': 'This leave application has already been approved.',
                'application': {
                    'emp_name': app_data.get('emp_name'),
                    'emp_no': app_data.get('emp_no'),
                    'leave_type': app_data.get('leave_type'),
                    'date_from': app_data.get('date_from'),
                    'date_to': app_data.get('date_to'),
                    'status': current_status
                }
            }), 200
        
        if current_status == 'Rejected':
            return jsonify({
                'success': False,
                'error': 'already_rejected',
                'message': 'This leave application has already been rejected. It cannot be approved now.',
                'application': {
                    'emp_name': app_data.get('emp_name'),
                    'emp_no': app_data.get('emp_no'),
                    'leave_type': app_data.get('leave_type'),
                    'date_from': app_data.get('date_from'),
                    'date_to': app_data.get('date_to'),
                    'status': current_status
                }
            }), 200
        
        # Read optional manager comment from query string
        manager_comment = request.args.get('manager_comment', '').strip() or None

        # Process approval
        result = update_leave_application_status(
            app_id,
            token,
            'Approved',
            approved_by=app_data.get('manager'),
            comments=manager_comment
        )
        
        # Fetch latest leave balances
        leave_balances = []
        try:
            summary = get_employee_leave_summary(app_data['emp_no'])
            if summary:
                # Map codes to full names and create the required structure
                type_map = {
                    'CL': 'Casual Leave (CL)',
                    'SL': 'Sick Leave (SL)',
                    'EL': 'Earned Leave (EL)',
                    'OH': 'Optional Holiday (OH)',
                    'ML': 'Maternity Leave (ML)',
                    'PL': 'Paternity Leave (PL)'
                }
                
                # Show standard leaves
                for code in ['CL', 'SL', 'EL', 'OH']:
                    leave_balances.append({
                        "type": type_map.get(code, code),
                        "remaining": summary['remaining'].get(code, 0),
                        "total": summary['allocated'].get(code, 0)
                    })
                
                # Add ML/PL only if allocated > 0
                if summary['allocated'].get('ML', 0) > 0:
                    leave_balances.append({
                        "type": type_map['ML'],
                        "remaining": summary['remaining'].get('ML', 0),
                        "total": summary['allocated'].get('ML', 0)
                    })
                if summary['allocated'].get('PL', 0) > 0:
                    leave_balances.append({
                        "type": type_map['PL'],
                        "remaining": summary['remaining'].get('PL', 0),
                        "total": summary['allocated'].get('PL', 0)
                    })
                    
        except Exception as e:
            print(f"Error fetching leave balances for approval response: {e}")

        if result:
            # --- WebSocket: push real-time notification to the employee ---
            try:
                socketio.emit('notification', {
                    'type': 'leave_update',
                    'status': 'Approved',
                    'leave_type': app_data.get('leave_type'),
                    'date_from': str(app_data.get('date_from')),
                    'date_to': str(app_data.get('date_to')),
                    'actioned_by': app_data.get('manager', 'Manager'),
                    'comments': None,
                    'is_read': False
                }, room=app_data.get('emp_no'))
                print(f"[WS] Notification pushed to room: {app_data.get('emp_no')}")
            except Exception as ws_err:
                print(f"[WS] Push failed (non-fatal): {ws_err}")

            # Send email notification to employee (with optional manager comment)
            notification_sent = False
            try:
                emp_email = get_employee_email_by_emp_no(app_data.get('emp_no'))
                if emp_email:
                    send_approval_rejection_email(
                        emp_name=app_data.get('emp_name'),
                        emp_no=app_data.get('emp_no'),
                        employee_email=emp_email,
                        manager_name=app_data.get('manager', 'Manager'),
                        leave_type=app_data.get('leave_type'),
                        date_from=str(app_data.get('date_from')),
                        date_to=str(app_data.get('date_to')),
                        status='Approved',
                        comments=manager_comment
                    )
                    notification_sent = True
                    print(f"[APPROVE] Employee notification email sent to {emp_email}")
                else:
                    print(f"[APPROVE] No email found for emp_no={app_data.get('emp_no')}, skipping notification")
            except Exception as email_err:
                print(f"[APPROVE] Email notification failed: {email_err}")

            return jsonify({
                'success': True,
                'message': 'Leave approved successfully.',
                'notification_sent': notification_sent,
                'application': {
                    'emp_name': app_data.get('emp_name'),
                    'emp_no': app_data.get('emp_no'),
                    'leave_type': app_data.get('leave_type'),
                    'date_from': app_data.get('date_from'),
                    'date_to': app_data.get('date_to'),
                    'reason': app_data.get('reason'),
                    'status': 'Approved',
                    'designation': 'Software Engineer', # Placeholder
                    'department': 'Engineering',        # Placeholder
                    'leave_balances': leave_balances
                }
            }), 200
        else:
            return jsonify({
                'success': False,
                'error': 'update_failed',
                'message': 'Failed to update leave application status.'
            }), 500
    
    except Exception as e:
        print(f"Error in /api/approve-leave: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': 'server_error',
            'message': f'An error occurred: {str(e)}'
        }), 500


@app.route('/api/decline-leave/<int:app_id>/<token>', methods=['GET'])
def decline_leave_api(app_id, token):
    """Manager declines leave application - Returns JSON for Next.js frontend"""
    try:
        # Get application details and validate token
        app_data = get_leave_application_by_token(app_id, token)
        
        if not app_data:
            return jsonify({
                'success': False,
                'error': 'invalid_token',
                'message': 'Invalid or expired token. Please contact HR.'
            }), 404
        
        # Check if already processed (prevent double-action)
        current_status = app_data.get('status', '')
        if current_status == 'Rejected':
            return jsonify({
                'success': False,
                'error': 'already_rejected',
                'message': 'This leave application has already been rejected.',
                'application': {
                    'emp_name': app_data.get('emp_name'),
                    'emp_no': app_data.get('emp_no'),
                    'leave_type': app_data.get('leave_type'),
                    'date_from': app_data.get('date_from'),
                    'date_to': app_data.get('date_to'),
                    'status': current_status
                }
            }), 200
        
        if current_status == 'Approved':
            return jsonify({
                'success': False,
                'error': 'already_approved',
                'message': 'This leave application has already been approved. It cannot be rejected now.',
                'application': {
                    'emp_name': app_data.get('emp_name'),
                    'emp_no': app_data.get('emp_no'),
                    'leave_type': app_data.get('leave_type'),
                    'date_from': app_data.get('date_from'),
                    'date_to': app_data.get('date_to'),
                    'status': current_status
                }
            }), 200
        
        # Read optional manager comment from query string
        manager_comment = request.args.get('manager_comment', '').strip() or None

        # Process rejection
        result = update_leave_application_status(
            app_id,
            token,
            'Rejected',
            approved_by=app_data.get('manager'),
            comments=manager_comment
        )
        
        if result:
            # --- WebSocket: push real-time notification to the employee ---
            try:
                socketio.emit('notification', {
                    'type': 'leave_update',
                    'status': 'Rejected',
                    'leave_type': app_data.get('leave_type'),
                    'date_from': str(app_data.get('date_from')),
                    'date_to': str(app_data.get('date_to')),
                    'actioned_by': app_data.get('manager', 'Manager'),
                    'comments': None,
                    'is_read': False
                }, room=app_data.get('emp_no'))
                print(f"[WS] Rejection notification pushed to room: {app_data.get('emp_no')}")
            except Exception as ws_err:
                print(f"[WS] Push failed (non-fatal): {ws_err}")

            # Send email notification to employee (with optional manager comment)
            notification_sent = False
            try:
                emp_email = get_employee_email_by_emp_no(app_data.get('emp_no'))
                if emp_email:
                    send_approval_rejection_email(
                        emp_name=app_data.get('emp_name'),
                        emp_no=app_data.get('emp_no'),
                        employee_email=emp_email,
                        manager_name=app_data.get('manager', 'Manager'),
                        leave_type=app_data.get('leave_type'),
                        date_from=str(app_data.get('date_from')),
                        date_to=str(app_data.get('date_to')),
                        status='Rejected',
                        comments=manager_comment
                    )
                    notification_sent = True
                    print(f"[DECLINE] Employee notification email sent to {emp_email}")
                else:
                    print(f"[DECLINE] No email found for emp_no={app_data.get('emp_no')}, skipping notification")
            except Exception as email_err:
                print(f"[DECLINE] Email notification failed: {email_err}")

            return jsonify({
                'success': True,
                'message': 'Leave application rejected successfully.',
                'notification_sent': notification_sent,
                'application': {
                    'emp_name': app_data.get('emp_name'),
                    'emp_no': app_data.get('emp_no'),
                    'leave_type': app_data.get('leave_type'),
                    'date_from': app_data.get('date_from'),
                    'date_to': app_data.get('date_to'),
                    'reason': app_data.get('reason'),
                    'status': 'Rejected'
                }
            }), 200
        else:
            return jsonify({
                'success': False,
                'error': 'update_failed',
                'message': 'Failed to update leave application status.'
            }), 500
    
    except Exception as e:
        print(f"Error in /api/decline-leave: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': 'server_error',
            'message': f'An error occurred: {str(e)}'
        }), 500



@app.route('/api/leave-action', methods=['GET'])
def leave_action_handler():
    """
    Step 1 of the two-step email action flow.
    When a manager clicks Approve / Reject in the email, they land here.
    This renders a branded confirmation page with an optional comment textarea.
    The manager then submits the form which POSTs to /api/leave-action/confirm.
    """
    try:
        action = request.args.get('action')
        app_id = request.args.get('id')
        token  = request.args.get('token')

        print(f"[LEAVE ACTION] action={action}, app_id={app_id}")

        if not all([action, app_id, token]):
            return "Missing required parameters.", 400

        app_data = get_leave_application_by_token(app_id, token)
        if not app_data:
            return "Invalid or expired link. Please contact HR.", 404

        current_status = app_data.get('status', '')
        emp_name   = app_data.get('emp_name', 'Employee')
        leave_type = app_data.get('leave_type', '')
        date_from  = str(app_data.get('date_from', ''))
        date_to    = str(app_data.get('date_to', ''))

        # Already actioned?
        if current_status in ['Approved', 'Rejected']:
            return render_template_string("""
            <!DOCTYPE html><html><head><meta charset="UTF-8">
            <title>Already Actioned</title></head>
            <body style="margin:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;
                         background:#f5f7fa;display:flex;align-items:center;justify-content:center;min-height:100vh;">
                <div style="background:#fff;border-radius:12px;box-shadow:0 4px 12px rgba(0,0,0,.1);
                            padding:40px 36px;max-width:440px;text-align:center;">
                    <div style="font-size:48px;">&#9888;</div>
                    <h2 style="color:#f59e0b;margin:12px 0 8px;">Already Actioned</h2>
                    <p style="color:#555;">This leave request has already been
                        <strong>{{ status }}</strong>. No further action is needed.</p>
                    <script>setTimeout(function(){window.close();},5000);</script>
                </div>
            </body></html>
            """, status=current_status)

        if action not in ('approve', 'reject'):
            return "Invalid action.", 400

        is_approve   = (action == 'approve')
        action_label = 'Approve' if is_approve else 'Reject'
        btn_color    = '#16a34a' if is_approve else '#dc2626'
        header_grad  = ('linear-gradient(135deg,#22c55e,#16a34a)' if is_approve
                        else 'linear-gradient(135deg,#f87171,#dc2626)')
        icon_svg     = ('<svg xmlns="http://www.w3.org/2000/svg" width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>'
                        if is_approve else
                        '<svg xmlns="http://www.w3.org/2000/svg" width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>')
        btn_icon_svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:middle;margin-right:6px"><polyline points="20 6 9 17 4 12"></polyline></svg>'
                        if is_approve else
                        '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:middle;margin-right:6px"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>')

        return render_template_string("""
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width,initial-scale=1">
            <title>Confirm Leave {{ action_label }}</title>
            <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
            <style>
                *{box-sizing:border-box;margin:0;padding:0;}
                body{font-family:'Inter',system-ui,sans-serif;
                     background:#f1f5f9;min-height:100vh;display:flex;
                     align-items:center;justify-content:center;padding:24px;}
                .card{background:#fff;border-radius:20px;
                      box-shadow:0 8px 30px rgba(0,0,0,.10),0 1px 3px rgba(0,0,0,.06);
                      max-width:500px;width:100%;overflow:hidden;}
                .header{background:{{ header_grad }};padding:32px 28px;text-align:center;color:#fff;}
                .icon-wrap{width:60px;height:60px;border-radius:50%;
                           background:rgba(255,255,255,.22);margin:0 auto 14px;
                           display:flex;align-items:center;justify-content:center;}
                .header h1{font-size:21px;font-weight:700;letter-spacing:-.3px;}
                .header p{margin-top:5px;font-size:13px;opacity:.85;font-weight:400;}
                .body{padding:28px;}
                .section-title{font-size:11px;font-weight:600;text-transform:uppercase;
                               letter-spacing:.8px;color:#94a3b8;margin-bottom:12px;}
                .details-box{background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;
                             padding:16px 20px;margin-bottom:20px;}
                .info-row{display:flex;justify-content:space-between;align-items:center;
                          padding:7px 0;border-bottom:1px solid #f0f4f8;font-size:14px;}
                .info-row:last-child{border-bottom:none;padding-bottom:0;}
                .info-row:first-child{padding-top:0;}
                .info-row .lbl{color:#64748b;font-weight:500;}
                .info-row .val{color:#1e293b;font-weight:600;}
                .comment-box{background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;
                             padding:16px 20px;margin-bottom:20px;}
                textarea{width:100%;border:1.5px solid #e2e8f0;border-radius:10px;
                         padding:12px 14px;font-size:14px;font-family:inherit;
                         resize:vertical;min-height:90px;outline:none;background:#fff;
                         color:#1e293b;transition:border-color .2s,box-shadow .2s;}
                textarea:focus{border-color:{{ btn_color }};box-shadow:0 0 0 3px {{ btn_color }}22;}
                .btn{display:flex;width:100%;padding:14px;border:none;
                     border-radius:12px;font-size:15px;font-weight:700;
                     color:#fff;cursor:pointer;transition:opacity .18s,transform .1s;
                     background:{{ btn_color }};letter-spacing:.2px;
                     align-items:center;justify-content:center;}
                .btn:hover{opacity:.9;}
                .btn:active{transform:scale(.98);}
                .hint{font-size:12px;color:#94a3b8;text-align:center;margin-top:12px;line-height:1.5;}
            </style>
        </head>
        <body>
            <div class="card">
                <div class="header">
                    <div class="icon-wrap">{{ icon_svg | safe }}</div>
                    <h1>Confirm {{ action_label }}</h1>
                    <p>{{ emp_name }}'s leave request</p>
                </div>
                <div class="body">
                    <div class="details-box">
                        <p class="section-title">Leave Details</p>
                        <div class="info-row">
                            <span class="lbl">Leave Type</span>
                            <span class="val">{{ leave_type }}</span>
                        </div>
                        <div class="info-row">
                            <span class="lbl">From</span>
                            <span class="val">{{ date_from }}</span>
                        </div>
                        <div class="info-row">
                            <span class="lbl">To</span>
                            <span class="val">{{ date_to }}</span>
                        </div>
                    </div>

                    <form method="POST" action="/api/leave-action/confirm">
                        <input type="hidden" name="app_id" value="{{ app_id }}">
                        <input type="hidden" name="token" value="{{ token }}">
                        <input type="hidden" name="action" value="{{ action }}">

                        <div class="comment-box">
                            <p class="section-title">Add a Comment <span style="font-weight:400;text-transform:none;color:#cbd5e1;font-size:11px;">(optional)</span></p>
                            <textarea name="comment"
                                placeholder="Add a note for the employee (e.g. reason for rejection, instructions, etc.)"
                            ></textarea>
                        </div>

                        <button type="submit" class="btn">
                            {{ btn_icon_svg | safe }} Confirm {{ action_label }}
                        </button>
                        <p class="hint">The employee will receive an email notification immediately after you confirm.</p>
                    </form>
                </div>
            </div>
        </body>
        </html>
        """,
        action=action, action_label=action_label, btn_color=btn_color,
        header_grad=header_grad, icon_svg=icon_svg, btn_icon_svg=btn_icon_svg,
        emp_name=emp_name, leave_type=leave_type, date_from=date_from, date_to=date_to,
        app_id=app_id, token=token)

    except Exception as e:
        print(f"[LEAVE ACTION] Error: {str(e)}")
        return f"An error occurred: {str(e)}", 500


@app.route('/api/leave-action/confirm', methods=['POST'])
def leave_action_confirm():
    """
    Step 2 of the two-step email action flow.
    Receives the form POST from leave_action_handler, finalises the DB status,
    sends the employee a notification email (with optional manager comment),
    and pushes a WebSocket notification.
    """
    try:
        app_id  = request.form.get('app_id')
        token   = request.form.get('token')
        action  = request.form.get('action')
        comment = request.form.get('comment', '').strip() or None

        print(f"[LEAVE CONFIRM] action={action}, app_id={app_id}, comment={comment!r}")

        if not all([app_id, token, action]):
            return "Missing required parameters.", 400

        app_data = get_leave_application_by_token(app_id, token)
        if not app_data:
            return "Invalid or expired link.", 404

        current_status = app_data.get('status', '')
        emp_name  = app_data.get('emp_name', 'Employee')
        emp_no    = app_data.get('emp_no', '')
        manager   = app_data.get('manager', 'Manager')
        manager_email = app_data.get('manager_email', '')
        leave_type = app_data.get('leave_type', '')
        date_from  = str(app_data.get('date_from', ''))
        date_to    = str(app_data.get('date_to', ''))

        if current_status in ['Approved', 'Rejected']:
            return render_template_string("""
            <!DOCTYPE html><html><head><meta charset="UTF-8"><title>Already Actioned</title></head>
            <body style="font-family:sans-serif;text-align:center;padding:60px;">
                <h2 style="color:#f59e0b;">Already Actioned</h2>
                <p>This request was already <strong>{{ status }}</strong>.</p>
                <script>setTimeout(function(){window.close();},4000);</script>
            </body></html>
            """, status=current_status)

        if action == 'approve':
            new_status = 'Approved'
        elif action == 'reject':
            new_status = 'Rejected'
        else:
            return "Invalid action.", 400

        # 1. Update DB
        result = update_leave_application_status(
            app_id, token, new_status,
            approved_by=manager,
            comments=comment
        )

        if not result:
            return "Database update failed. Please try again or contact HR.", 500

        # 2. WebSocket push to employee
        try:
            socketio.emit('notification', {
                'type': 'leave_update',
                'status': new_status,
                'leave_type': leave_type,
                'date_from': date_from,
                'date_to': date_to,
                'actioned_by': manager,
                'comments': comment,
                'is_read': False
            }, room=emp_no)
            print(f"[WS] Notification pushed to room: {emp_no}")
        except Exception as ws_err:
            print(f"[WS] Push failed (non-fatal): {ws_err}")

        # 3. Send notification email to employee
        email_sent = False
        try:
            emp_email = get_employee_email_by_emp_no(emp_no)
            print(f"[LEAVE CONFIRM] emp_email={emp_email}, manager_email={manager_email}")
            if emp_email:
                result = send_approval_rejection_email(
                    emp_name=emp_name,
                    emp_no=emp_no,
                    employee_email=emp_email,
                    manager_name=manager,
                    manager_email=manager_email,
                    leave_type=leave_type,
                    date_from=date_from,
                    date_to=date_to,
                    status=new_status,
                    comments=comment
                )
                if result and result.get('success'):
                    email_sent = True
                    print(f"[LEAVE CONFIRM] Notification email sent to {emp_email}")
                else:
                    err = result.get('error', 'Unknown error') if result else 'No result returned'
                    print(f"[LEAVE CONFIRM] Email send failed: {err}")
            else:
                print(f"[LEAVE CONFIRM] No email found for emp_no={emp_no}")
        except Exception as email_err:
            import traceback
            print(f"[LEAVE CONFIRM] Email failed (non-fatal): {email_err}")
            traceback.print_exc()

        # 4. Success page
        is_approve   = (new_status == 'Approved')
        result_color = '#16a34a' if is_approve else '#dc2626'
        result_grad  = ('linear-gradient(135deg,#22c55e,#16a34a)' if is_approve
                        else 'linear-gradient(135deg,#f87171,#dc2626)')
        result_icon_svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>'
                           if is_approve else
                           '<svg xmlns="http://www.w3.org/2000/svg" width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>')
        email_note   = ('A notification email has been sent to the employee.'
                        if email_sent else
                        'Email notification could not be sent, but the status was updated.')

        return render_template_string("""
        <!DOCTYPE html>
        <html>
        <head><meta charset="UTF-8"><title>Action Confirmed</title>
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
        <style>
            *{box-sizing:border-box;margin:0;padding:0;}
            body{font-family:'Inter',system-ui,sans-serif;background:#f1f5f9;
                 display:flex;align-items:center;justify-content:center;min-height:100vh;padding:24px;}
            .card{background:#fff;border-radius:20px;
                  box-shadow:0 8px 30px rgba(0,0,0,.10),0 1px 3px rgba(0,0,0,.06);
                  max-width:420px;width:100%;overflow:hidden;text-align:center;}
            .top{background:{{ grad }};padding:36px 28px 28px;}
            .icon-ring{width:72px;height:72px;border-radius:50%;background:rgba(255,255,255,.22);
                       margin:0 auto 16px;display:flex;align-items:center;justify-content:center;}
            .badge{display:inline-block;background:rgba(255,255,255,.25);color:#fff;
                   padding:5px 18px;border-radius:20px;font-weight:700;
                   font-size:12px;letter-spacing:1.5px;margin-bottom:12px;}
            .top h2{color:#fff;font-size:20px;font-weight:700;letter-spacing:-.2px;}
            .body{padding:28px;}
            .body p{color:#475569;font-size:15px;line-height:1.65;}
            .body strong{color:#1e293b;}
            .comment-note{margin-top:16px;background:#fffbeb;border-left:3px solid #f59e0b;
                          border-radius:0 10px 10px 0;padding:12px 16px;text-align:left;
                          font-size:14px;color:#92400e;}
            .email-note{margin-top:20px;font-size:13px;color:#94a3b8;}
        </style></head>
        <body>
            <div class="card">
                <div class="top">
                    <div class="icon-ring">{{ icon_svg | safe }}</div>
                    <div class="badge">{{ status | upper }}</div>
                    <h2>Action Confirmed</h2>
                </div>
                <div class="body">
                    <p>You have <strong>{{ status }}</strong> the leave request for <strong>{{ emp_name }}</strong>.</p>
                    {% if comment %}
                    <div class="comment-note">
                        <strong>Your comment:</strong> {{ comment }}
                    </div>
                    {% endif %}
                    <p class="email-note">{{ email_note }}</p>
                </div>
            </div>
            <script>setTimeout(function(){window.close();},6000);</script>
        </body>
        </html>
        """,
        status=new_status, emp_name=emp_name, comment=comment,
        color=result_color, grad=result_grad, icon_svg=result_icon_svg, email_note=email_note)

    except Exception as e:
        print(f"[LEAVE CONFIRM] Error: {str(e)}")
        import traceback; traceback.print_exc()
        return f"An error occurred: {str(e)}", 500



# ==================== NOTIFICATION ENDPOINTS ====================

@app.route('/api/notifications', methods=['GET'])
@app.route('/notifications', methods=['GET'])  # alias – frontend may omit /api/ prefix
@login_required
def get_notifications():
    """
    Returns unified notifications for the logged-in employee (Leave + Expense).
    """
    try:
        emp_no = session.get('emp_no')
        from db_connection import get_connection, normalize_emp_no
        emp_no = normalize_emp_no(emp_no)
        
        conn = get_connection()
        cursor = conn.cursor()
        
        # Defensive check for the notification_read column
        cursor.execute("SELECT COL_LENGTH('leave_applications_details', 'notification_read')")
        col_exists = cursor.fetchone()[0] is not None
        is_read_src = "ISNULL(la.notification_read, 0)" if col_exists else "0"

        # Unified query to pull from leave_applications_details and hrms.notifications
        query = f"""
            SELECT 
                application_id AS id, 
                'LEAVE' AS type, 
                CASE WHEN status = 'Approved' THEN 'Leave Approved' ELSE 'Leave Rejected' END AS title,
                'Your ' + COALESCE(lt.leave_code, 'Leave') + ' from ' + CAST(la.date_from AS VARCHAR) + ' to ' + CAST(la.date_to AS VARCHAR) + ' was ' + LOWER(la.status) + '.' AS message,
                {is_read_src} AS is_read,
                TRY_CAST(COALESCE(la.updated_date, la.applied_date) AS DATETIME2) AS created_at
            FROM leave_applications_details la
            LEFT JOIN leave_types lt ON la.leave_type_id = lt.leave_type_id
            WHERE la.emp_no = ? AND la.status IN ('Approved', 'Rejected')

            UNION ALL

            SELECT 
                id, 
                type, 
                title, 
                message, 
                is_read, 
                TRY_CAST(created_at AS DATETIME2) AS created_at
            FROM hrms.notifications
            WHERE emp_id = ?
            ORDER BY created_at DESC
        """
        cursor.execute(query, (emp_no, emp_no))
        rows = cursor.fetchall()
        
        notifications = []
        for row in rows:
            created_at = row[5]
            created_at_str = created_at.isoformat() if created_at and hasattr(created_at, 'isoformat') else str(created_at)
            notifications.append({
                'id': row[0],
                'type': row[1],
                'title': row[2],
                'message': row[3],
                'is_read': bool(row[4]),
                'created_at': created_at_str
            })
            
        unread_count = sum(1 for n in notifications if not n['is_read'])
        return jsonify({
            'success': True,
            'notifications': notifications,
            'unread_count': unread_count
        })
    except Exception as e:
        print(f"[NOTIFICATIONS] Error: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e),
            'notifications': [],
            'unread_count': 0
        }), 500


@app.route('/api/notifications/mark-read', methods=['POST'])
@login_required
def mark_notifications_read():
    """
    Marks notifications as read. 
    Accepts: { notif_id, source: 'expense'|'leave' }
    If no notif_id, marks all in that source.
    """
    try:
        emp_no = session.get('emp_no')
        data = request.json or {}
        notif_id = data.get('notif_id') or data.get('application_id')
        source = data.get('source', 'leave').lower()
        
        from db_connection import get_connection
        conn = get_connection()
        cursor = conn.cursor()
        
        if source == 'leave':
            from db_connection import mark_leave_notification_read
            mark_leave_notification_read(emp_no, notif_id)
        else:
            if notif_id:
                cursor.execute("UPDATE hrms.notifications SET is_read = 1 WHERE id = ? AND emp_id = ?", (notif_id, emp_no))
            else:
                cursor.execute("UPDATE hrms.notifications SET is_read = 1 WHERE emp_id = ?", (emp_no,))
            conn.commit()
            
        return jsonify({'success': True})
    except Exception as e:
        print(f"[NOTIFICATIONS] mark-read error: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500



# ==================== TIMESHEET ENDPOINTS ====================

@app.route('/api/timesheet/team', methods=['GET'])
@login_required
def timesheet_team():
    """Return the list of employees this user is allowed to view timesheets for."""
    try:
        emp_no = session.get('emp_no')
        email  = session.get('email', '')
        info = get_timesheet_employee_info(emp_no, email=email)
        resolved_emp_no = info['emp_no'] if info else emp_no
        
        team = get_viewable_employees(resolved_emp_no)
        return jsonify({'success': True, 'team': team})
    except Exception as e:
        print(f"[TIMESHEET] /team error: {e}")
        return jsonify({'success': False, 'error': str(e), 'team': []}), 500

@app.route('/api/employee-details/team', methods=['GET'])
@login_required
def employee_details_team():
    """Return the list of employees this user is allowed to view details for."""
    try:
        from db_connection import get_employee_details_viewable_team, normalize_emp_no
        emp_no = session.get('emp_no')
        own_real_emp_no = normalize_emp_no(emp_no)
        
        team = get_employee_details_viewable_team(own_real_emp_no)
        return jsonify({'success': True, 'team': team})
    except Exception as e:
        print(f"[EMPLOYEE DETAILS] /team error: {e}")
        return jsonify({'success': False, 'error': str(e), 'team': []}), 500

@app.route('/api/timesheet/employee-info', methods=['GET'])
@login_required
def timesheet_employee_info():
    """Return employee name, manager and emp_no from employee_leave_summary."""
    try:
        emp_no = session.get('emp_no')
        email  = session.get('email', '')
        
        # Check if they are trying to view a different user
        view_emp_no = request.args.get('view_emp_no')
        view_emp_name = None
        if view_emp_no:
            # Must resolve own emp_no first for permission check
            own_info = get_timesheet_employee_info(emp_no, email=email)
            own_real_emp_no = own_info['emp_no'] if own_info else emp_no
            
            allowed_team = get_viewable_employees(own_real_emp_no)
            target_entry = next((e for e in allowed_team if e['emp_no'] == view_emp_no), None)
            
            if not target_entry:
                return jsonify({'success': False, 'error': 'Not authorized to view this employee'}), 403
            
            # Switch target emp_no to the viewed one
            emp_no = view_emp_no
            view_emp_name = target_entry['emp_name']
            email = None 
        
        info = get_timesheet_employee_info(emp_no, email=email)
        if info:
            return jsonify({'success': True, 'data': info})
            
        # Fallback to hierarchy data or session data if summary table doesn't have a record
        return jsonify({
            'success': True,
            'data': {
                'emp_no': emp_no,
                'emp_name': view_emp_name or session.get('emp_name', ''),
                'manager': ''
            }
        })
    except Exception as e:
        print(f"[TIMESHEET] /employee-info error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/timesheet/projects', methods=['GET'])
@login_required
def timesheet_projects():
    """Return projects assigned to the logged-in employee."""
    try:
        emp_no = session.get('emp_no')
        email  = session.get('email', '')
        # Resolve real emp_no in case session stores an email-prefix
        info = get_timesheet_employee_info(emp_no, email=email)
        resolved_emp_no = info['emp_no'] if info else emp_no

        # Support viewing projects for another employee
        view_emp_no = request.args.get('view_emp_no')
        if view_emp_no:
            allowed_team = get_viewable_employees(resolved_emp_no)
            if not any(e['emp_no'] == view_emp_no for e in allowed_team):
                return jsonify({'success': False, 'error': 'Not authorized'}), 403
            
            # Resolve the viewed employee's official emp_no
            view_info = get_timesheet_employee_info(view_emp_no)
            resolved_emp_no = view_info['emp_no'] if view_info else view_emp_no

        projects = get_employee_projects(resolved_emp_no)
        return jsonify({'success': True, 'projects': projects})
    except Exception as e:
        print(f"[TIMESHEET] /projects error: {e}")
        return jsonify({'success': False, 'error': str(e), 'projects': []}), 500


@app.route('/api/timesheet/holidays', methods=['GET'])
@login_required
def timesheet_holidays():
    """Return all company holidays from the holidays table."""
    try:
        holidays = get_holidays_list()
        return jsonify({'success': True, 'holidays': holidays})
    except Exception as e:
        print(f"[TIMESHEET] /holidays error: {e}")
        return jsonify({'success': False, 'error': str(e), 'holidays': []}), 500


@app.route('/api/timesheet/monthly', methods=['GET'])
@login_required
def timesheet_monthly():
    """
    Return per-day summary for the logged-in employee.
    Query params: year (int), month (int, 1-12)
    Response: { success, days: { 'YYYY-MM-DD': { total_hours, status } } }
    """
    try:
        emp_no = session.get('emp_no')
        email  = session.get('email', '')
        info = get_timesheet_employee_info(emp_no, email=email)
        resolved_emp_no = info['emp_no'] if info else emp_no
        
        view_emp_no = request.args.get('view_emp_no')
        if view_emp_no:
            allowed_team = get_viewable_employees(resolved_emp_no)
            if not any(e['emp_no'] == view_emp_no for e in allowed_team):
                return jsonify({'success': False, 'error': 'Not authorized'}), 403
            
            # Resolve the viewed employee's official emp_no
            view_info = get_timesheet_employee_info(view_emp_no)
            resolved_emp_no = view_info['emp_no'] if view_info else view_emp_no
            
        year  = request.args.get('year',  type=int)
        month = request.args.get('month', type=int)
        if not year or not month:
            return jsonify({'success': False, 'error': 'year and month are required'}), 400
        days = get_monthly_timesheet(resolved_emp_no, year, month)
        return jsonify({'success': True, 'days': days})
    except Exception as e:
        print(f"[TIMESHEET] /monthly error: {e}")
        return jsonify({'success': False, 'error': str(e), 'days': {}}), 500


@app.route('/api/timesheet/day', methods=['GET'])
@login_required
def timesheet_day():
    """
    Return all entries for a specific date.
    Query param: date (YYYY-MM-DD)
    Response: { success, entries: [...], status: 'draft'|'submitted' }
    """
    try:
        emp_no    = session.get('emp_no')
        email     = session.get('email', '')
        info = get_timesheet_employee_info(emp_no, email=email)
        resolved_emp_no = info['emp_no'] if info else emp_no
        
        view_emp_no = request.args.get('view_emp_no')
        if view_emp_no:
            allowed_team = get_viewable_employees(resolved_emp_no)
            if not any(e['emp_no'] == view_emp_no for e in allowed_team):
                return jsonify({'success': False, 'error': 'Not authorized'}), 403
            
            # Resolve the viewed employee's official emp_no
            view_info = get_timesheet_employee_info(view_emp_no)
            resolved_emp_no = view_info['emp_no'] if view_info else view_emp_no
            
        work_date = request.args.get('date', '').strip()
        if not work_date:
            return jsonify({'success': False, 'error': 'date param required (YYYY-MM-DD)'}), 400
        entries = get_day_timesheet(resolved_emp_no, work_date)
        # Determine overall day status: submitted if any entry is submitted
        status = 'submitted' if any(e['status'] == 'submitted' for e in entries) else 'draft'
        return jsonify({'success': True, 'entries': entries, 'status': status})
    except Exception as e:
        print(f"[TIMESHEET] /day error: {e}")
        return jsonify({'success': False, 'error': str(e), 'entries': [], 'status': 'draft'}), 500


@app.route('/api/timesheet/submit', methods=['POST'])
@login_required
def timesheet_submit():
    """
    Submit or re-submit timesheet entries for a given day.
    Body: { work_date: 'YYYY-MM-DD', entries: [{project_id, hours_spent, task_description}] }
    Enforces: within 7-calendar-day editing window, total hours <= 24, at least 1 entry.
    Allows re-submission within the 7-day window by deleting and re-inserting entries.
    """
    try:
        emp_no = session.get('emp_no')
        email  = session.get('email', '')
        # Resolve the real emp_no from the HR table
        info = get_timesheet_employee_info(emp_no, email=email)
        resolved_emp_no = info['emp_no'] if info else emp_no

        data      = request.get_json(force=True, silent=True) or {}
        work_date = data.get('work_date', '').strip()
        entries   = data.get('entries', [])

        if not work_date:
            return jsonify({'success': False, 'error': 'work_date is required (YYYY-MM-DD)'}), 400

        # Only consider rows that are "complete" according to rules:
        # project_id, hours_spent > 0, and non-empty task_description
        filtered = []
        for e in entries:
            try:
                hrs = float(e.get('hours_spent', 0))
            except (TypeError, ValueError):
                hrs = 0
            desc = (e.get('task_description') or '').strip()
            project_id = (e.get('project_id') or '').strip()
            
            print(f"[TIMESHEET] Processing entry: project_id='{project_id}', hours={hrs}, desc='{desc[:30]}...'")
            
            if project_id and hrs > 0 and desc:
                filtered.append({
                    'project_id': project_id,
                    'hours_spent': hrs,
                    'task_description': desc
                })
                print(f"[TIMESHEET] Entry accepted: {len(filtered)} total")
            else:
                print(f"[TIMESHEET] Entry rejected - missing: project_id={bool(project_id)}, hours={hrs > 0}, desc={bool(desc)}")

        if not filtered:
            print(f"[TIMESHEET] No valid entries found from {len(entries)} submitted entries")
            return jsonify({'success': False, 'error': 'No valid entries to submit'}), 400

        print(f"[TIMESHEET] {len(filtered)} valid entries out of {len(entries)} submitted")

        # Validate total hours constraint on valid rows only
        total = sum(float(e.get('hours_spent', 0)) for e in filtered)
        if total > 24:
            return jsonify({'success': False, 'error': f'Total hours ({total}) cannot exceed 24'}), 400

        # ensure project_id belongs to this employee
        allowed = {p['project_id'] for p in get_employee_projects(resolved_emp_no)}
        for e in filtered:
            if e['project_id'] not in allowed:
                return jsonify({'success': False, 'error': 'Invalid project selected'}), 400

        result = submit_timesheet_entries(resolved_emp_no, work_date, filtered)
        return jsonify(result)

    except ValueError as ve:
        # Already submitted for this date
        return jsonify({'success': False, 'error': str(ve)}), 409
    except Exception as e:
        print(f"[TIMESHEET] /submit error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500
@app.route('/api/timesheet/manager/summary', methods=['GET'])
@login_required
def timesheet_manager_summary():
    """
    Fetch all timesheet entries for a reporting employee within a date range.
    Grouping by date is handled in the frontend for better flexibility.
    """
    try:
        emp_no = session.get('emp_no')
        email  = session.get('email', '')
        info = get_timesheet_employee_info(emp_no, email=email)
        mgr_emp_no = info['emp_no'] if info else emp_no
        
        view_emp_no = request.args.get('view_emp_no')
        start_date = request.args.get('start_date')
        end_date = request.args.get('end_date')
        
        if not view_emp_no or not start_date or not end_date:
            return jsonify({'success': False, 'error': 'Missing required params'}), 400
            
        allowed_team = get_viewable_employees(mgr_emp_no)
        if not any(e['emp_no'] == view_emp_no for e in allowed_team):
            return jsonify({'success': False, 'error': 'Not authorized'}), 403
            
        from db_connection import get_timesheets_by_range
        entries = get_timesheets_by_range(view_emp_no, start_date, end_date)
        return jsonify({'success': True, 'entries': entries})
    except Exception as e:
        print(f"[TIMESHEET] /manager/summary error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/timesheet/manager/approve', methods=['POST'])
@login_required
def timesheet_manager_approve():
    """
    Approve or reject a single day or a bulk range of timesheets for an employee.
    Body: { view_emp_no, status, remarks, date, start_date, end_date }
    """
    try:
        emp_no = session.get('emp_no')
        email  = session.get('email', '')
        info = get_timesheet_employee_info(emp_no, email=email)
        mgr_emp_no = info['emp_no'] if info else emp_no
        
        data = request.get_json(force=True, silent=True) or {}
        view_emp_no = data.get('view_emp_no')
        status = data.get('status')
        remarks = data.get('remarks', '')
        
        # single day or bulk?
        work_date = data.get('date')
        start_date = data.get('start_date')
        end_date = data.get('end_date')
        
        if not view_emp_no or not status:
            return jsonify({'success': False, 'error': 'Missing view_emp_no or status'}), 400
            
        allowed_team = get_viewable_employees(mgr_emp_no)
        if not any(e['emp_no'] == view_emp_no for e in allowed_team):
            return jsonify({'success': False, 'error': 'Not authorized'}), 403
            
        from db_connection import update_timesheet_approval, bulk_update_timesheet_approval
        
        if work_date:
            success = update_timesheet_approval(view_emp_no, work_date, status, remarks)
        elif start_date and end_date:
            success = bulk_update_timesheet_approval(view_emp_no, start_date, end_date, status, remarks)
        else:
            return jsonify({'success': False, 'error': 'Missing date or range'}), 400
            
        return jsonify({'success': success})
    except Exception as e:
        print(f"[TIMESHEET] /manager/approve error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/timesheet/summary/detail', methods=['GET'])
@login_required
def timesheet_summary_detail():
    """
    Fetch all timesheet entries for the logged-in employee within a date range.
    Grouping by date is handled in the frontend for better flexibility.
    """
    try:
        emp_no = session.get('emp_no')
        email  = session.get('email', '')
        info = get_timesheet_employee_info(emp_no, email=email)
        resolved_emp_no = info['emp_no'] if info else emp_no
        
        start_date = request.args.get('start_date')
        end_date = request.args.get('end_date')
        
        if not start_date or not end_date:
            return jsonify({'success': False, 'error': 'Missing required dates'}), 400
            
        from db_connection import get_timesheets_by_range
        entries = get_timesheets_by_range(resolved_emp_no, start_date, end_date)
        return jsonify({'success': True, 'entries': entries})
    except Exception as e:
        print(f"[TIMESHEET] /summary/detail error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/timesheet/summary', methods=['GET'])
@login_required
def timesheet_summary():
    """
    Get timesheet summary for an employee.
    Query param: emp_no (required)
    Response: { success, data: { total_hours_week, total_hours_month, days_submitted_week, ... } }
    """
    try:
        emp_no = request.args.get('emp_no', '').strip()
        
        if not emp_no:
            return jsonify({'success': False, 'error': 'emp_no is required'}), 400
        
        # Verify the employee is requesting their own data or is authorized
        session_emp_no = session.get('emp_no')
        if session_emp_no != emp_no:
            # Check if the session user is a manager who can view this employee
            info = get_timesheet_employee_info(session_emp_no, email=session.get('email', ''))
            resolved_session_emp_no = info['emp_no'] if info else session_emp_no
            
            allowed_team = get_viewable_employees(resolved_session_emp_no)
            if not any(e['emp_no'] == emp_no for e in allowed_team):
                return jsonify({'success': False, 'error': 'Not authorized to view this employee'}), 403
        
        # Resolve the target employee's official emp_no
        target_info = get_timesheet_employee_info(emp_no)
        resolved_emp_no = target_info['emp_no'] if target_info else emp_no
        
        summary = get_timesheet_summary(resolved_emp_no)
        
        if summary:
            return jsonify({'success': True, 'data': summary})
        else:
            return jsonify({'success': False, 'error': 'Failed to fetch timesheet summary'}), 500
            
    except Exception as e:
        print(f"[TIMESHEET] /summary error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500
# employee_details_bp was already registered at startup (line 76 area).


# ==================== ADMIN USER MANAGEMENT ENDPOINTS ====================

@app.route('/api/admin/users', methods=['GET'])
@admin_required
def get_admin_users():
    """Return all employees with their assigned roles as an array.

    Each employee object contains a 'roles' list:
      { "emp_id": "1060", "emp_name": "...", "email": "...",
        "roles": [{"role_id": 2, "role_name": "Manager"}, ...] }
    """
    conn = None
    cursor = None
    try:
        from db_connection import get_connection
        conn = get_connection()
        cursor = conn.cursor()

        # Fetch every (employee, role) pair — one row per role assignment.
        # Employees with no role still appear once with NULL role columns.
        query = """
        SELECT
            e.emp_no   AS EmpID,
            e.emp_name,
            e.emp_email,
            erm.Role_ID,
            r.Role_Name
        FROM employee_leave_summary e
        LEFT JOIN Employee_Role_Map erm ON e.emp_no = erm.EmpID
        LEFT JOIN Roles r ON erm.Role_ID = r.Role_id
        ORDER BY e.emp_name, erm.Role_ID
        """
        cursor.execute(query)
        rows = cursor.fetchall()

        # Group roles per employee using an ordered dict to preserve sort order
        from collections import OrderedDict
        emp_map = OrderedDict()
        for row in rows:
            emp_id, emp_name, emp_email, role_id, role_name = row
            if emp_id not in emp_map:
                emp_map[emp_id] = {
                    "emp_id":   emp_id,
                    "emp_name": emp_name,
                    "email":    emp_email,
                    "roles":    [],
                }
            if role_id is not None:
                emp_map[emp_id]["roles"].append({
                    "role_id":   role_id,
                    "role_name": role_name,
                })

        return jsonify({"success": True, "employees": list(emp_map.values())})

    except Exception as e:
        print(f"[ADMIN] GET /api/admin/users error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn:   conn.close()
        except Exception:
            pass


@app.route('/api/admin/roles', methods=['GET'])
@admin_required
def get_roles():
    """Return all rows from the Roles table."""
    conn = None
    cursor = None
    try:
        from db_connection import get_connection
        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT Role_id, Role_Name FROM Roles ORDER BY Role_id")
        rows = cursor.fetchall()

        roles = [{"role_id": row[0], "role_name": row[1]} for row in rows]
        return jsonify({"success": True, "roles": roles})

    except Exception as e:
        print(f"[ADMIN] GET /api/admin/roles error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn:   conn.close()
        except Exception:
            pass


@app.route('/api/admin/set-roles', methods=['POST'])
@admin_required
def set_roles():
    """Replace an employee's full set of roles in one call.

    Body: { "emp_id": "1070", "role_ids": [2, 5] }
    Send an empty list to remove all roles.
    """
    conn = None
    cursor = None
    try:
        data     = request.get_json(force=True, silent=True) or {}
        emp_id   = data.get("emp_id")
        role_ids = data.get("role_ids", [])  # list of ints

        if not emp_id:
            return jsonify({"success": False, "error": "emp_id is required"}), 400

        from db_connection import get_connection
        conn = get_connection()
        cursor = conn.cursor()

        # Step 1: remove all current roles for this employee
        cursor.execute("DELETE FROM Employee_Role_Map WHERE EmpID = ?", (emp_id,))

        # Step 2: insert the new set
        for role_id in role_ids:
            cursor.execute(
                "INSERT INTO Employee_Role_Map (EmpID, Role_ID) VALUES (?, ?)",
                (emp_id, int(role_id))
            )

        conn.commit()
        return jsonify({"success": True})

    except Exception as e:
        print(f"[ADMIN] POST /api/admin/set-roles error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn:   conn.close()
        except Exception:
            pass


@app.route('/api/admin/add-employee', methods=['POST'])
@admin_required
def add_employee():
    """Add a new employee and optionally assign a role.

    Body: { "emp_id": "1099", "emp_name": "Jane Doe",
            "email": "jane@company.com", "role_id": 1 }
    Returns the created employee record with role_name resolved from Roles.
    """
    conn = None
    cursor = None
    try:
        data     = request.get_json(force=True, silent=True) or {}
        emp_id   = data.get("emp_id",   "").strip()
        emp_name = data.get("emp_name", "").strip()
        email    = data.get("email",    "").strip()
        role_id  = data.get("role_id")  # optional

        if not emp_id or not emp_name:
            return jsonify({"success": False, "error": "emp_id and emp_name are required"}), 400

        from db_connection import get_connection
        conn = get_connection()
        cursor = conn.cursor()

        # Insert into employee_leave_summary (minimum required columns)
        cursor.execute(
            """
            INSERT INTO employee_leave_summary
                (emp_no, emp_name, emp_email,
                 consumed_cl, consumed_sl, consumed_el,
                 consumed_oh, consumed_ml, consumed_pl,
                 allocated_cl, allocated_sl, allocated_el,
                 allocated_oh, allocated_ml, allocated_pl)
            VALUES (?, ?, ?,
                    0, 0, 0, 0, 0, 0,
                    0, 0, 0, 0, 0, 0)
            """,
            (emp_id, emp_name, email if email else None)
        )

        # Assign role if provided
        role_name = None
        if role_id is not None:
            cursor.execute(
                "INSERT INTO Employee_Role_Map (EmpID, Role_ID) VALUES (?, ?)",
                (emp_id, role_id)
            )
            # Resolve role name for the response
            cursor.execute("SELECT Role_Name FROM Roles WHERE Role_id = ?", (role_id,))
            role_row = cursor.fetchone()
            if role_row:
                role_name = role_row[0]

        conn.commit()

        return jsonify({
            "success": True,
            "employee": {
                "emp_id":    emp_id,
                "emp_name":  emp_name,
                "email":     email,
                "role_id":   role_id,
                "role_name": role_name,
            }
        })

    except Exception as e:
        print(f"[ADMIN] POST /api/admin/add-employee error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn:   conn.close()
        except Exception:
            pass


@app.route('/api/admin/employee/<emp_id>', methods=['DELETE'])
@admin_required
def remove_employee(emp_id):
    """Delete an employee and their role mapping."""
    conn = None
    cursor = None
    try:
        from db_connection import get_connection
        conn = get_connection()
        cursor = conn.cursor()

        # Remove role mapping first (FK constraint)
        cursor.execute("DELETE FROM Employee_Role_Map WHERE EmpID = ?", (emp_id,))
        # Remove employee record
        cursor.execute("DELETE FROM employee_leave_summary WHERE emp_no = ?", (emp_id,))
        conn.commit()

        return jsonify({"success": True})

    except Exception as e:
        print(f"[ADMIN] DELETE /api/admin/employee/{emp_id} error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn:   conn.close()
        except Exception:
            pass


@app.route('/api/admin/teams/add-member', methods=['POST'])
@admin_required
def add_team_member():
    """Add an employee to a manager's team in Employees_hierarchy."""
    conn = None
    cursor = None
    try:
        data = request.get_json(force=True, silent=True) or {}
        emp_id   = str(data.get('emp_id',   '')).strip()
        mgr_id   = str(data.get('mgr_id',   '')).strip()

        if not emp_id or not mgr_id:
            return jsonify({'success': False, 'error': 'emp_id and mgr_id are required'}), 400

        from db_connection import get_connection
        conn = get_connection()
        cursor = conn.cursor()

        # Resolve names
        cursor.execute('SELECT emp_name FROM employee_leave_summary WHERE emp_no = ?', (emp_id,))
        emp_row = cursor.fetchone()
        if not emp_row:
            return jsonify({'success': False, 'error': 'Employee not found'}), 404
        emp_name = emp_row[0]

        cursor.execute('SELECT emp_name FROM employee_leave_summary WHERE emp_no = ?', (mgr_id,))
        mgr_row = cursor.fetchone()
        if not mgr_row:
            return jsonify({'success': False, 'error': 'Manager not found'}), 404
        mgr_name = mgr_row[0]

        # Upsert: update if exists, else insert
        cursor.execute('SELECT COUNT(*) FROM Employees_hierarchy WHERE EmpID = ?', (emp_id,))
        exists = cursor.fetchone()[0]
        if exists:
            cursor.execute(
                'UPDATE Employees_hierarchy SET ManagerID = ?, ManagerName = ? WHERE EmpID = ?',
                (mgr_id, mgr_name, emp_id)
            )
        else:
            cursor.execute(
                'INSERT INTO Employees_hierarchy (EmpID, EmpName, ManagerID, ManagerName) VALUES (?, ?, ?, ?)',
                (emp_id, emp_name, mgr_id, mgr_name)
            )
        conn.commit()
        return jsonify({'success': True})

    except Exception as e:
        print(f'[ADMIN] POST /api/admin/teams/add-member error: {e}')
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn:   conn.close()
        except Exception:
            pass


@app.route('/api/admin/teams/remove-member', methods=['POST'])
@admin_required
def remove_team_member():
    """Remove an employee from a manager's team (sets ManagerID to NULL)."""
    conn = None
    cursor = None
    try:
        data   = request.get_json(force=True, silent=True) or {}
        emp_id = str(data.get('emp_id', '')).strip()
        mgr_id = str(data.get('mgr_id', '')).strip()

        if not emp_id or not mgr_id:
            return jsonify({'success': False, 'error': 'emp_id and mgr_id are required'}), 400

        from db_connection import get_connection
        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute(
            'UPDATE Employees_hierarchy SET ManagerID = NULL, ManagerName = NULL WHERE EmpID = ? AND ManagerID = ?',
            (emp_id, mgr_id)
        )
        conn.commit()
        return jsonify({'success': True})

    except Exception as e:
        print(f'[ADMIN] POST /api/admin/teams/remove-member error: {e}')
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn:   conn.close()
        except Exception:
            pass


@app.route('/api/admin/teams', methods=['GET'])
@login_required
def get_teams():
    """Return all teams grouped by manager from Employees_hierarchy table.

    Response shape:
    {
        "success": true,
        "teams": [
            {
                "manager_id": "1001",
                "manager_name": "Alice Johnson",
                "members": [
                    {"emp_id": "1005", "emp_name": "Bob Smith"},
                    ...
                ]
            },
            ...
        ]
    }
    """
    conn = None
    cursor = None
    try:
        from db_connection import get_connection
        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT EmpID, EmpName, ManagerID, ManagerName
            FROM Employees_hierarchy
            WHERE ManagerID IS NOT NULL
            ORDER BY ManagerName, EmpName
        """)
        rows = cursor.fetchall()

        # Build a dict keyed by manager_id so we can group members
        teams = {}
        for row in rows:
            # Support both dict-style (pyodbc with DictCursor) and index access
            if hasattr(row, 'keys'):
                mgr_id   = row['ManagerID']
                mgr_name = row['ManagerName']
                emp_id   = row['EmpID']
                emp_name = row['EmpName']
            else:
                emp_id, emp_name, mgr_id, mgr_name = row[0], row[1], row[2], row[3]

            if mgr_id not in teams:
                teams[mgr_id] = {
                    "manager_id":   str(mgr_id),
                    "manager_name": mgr_name,
                    "members":      []
                }
            teams[mgr_id]["members"].append({
                "emp_id":   str(emp_id),
                "emp_name": emp_name
            })

        return jsonify({
            "success": True,
            "teams":   list(teams.values())
        })

    except Exception as e:
        print(f"[ADMIN] GET /api/admin/teams error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn:   conn.close()
        except Exception:
            pass


# ==================== PROJECT MANAGEMENT ENDPOINTS ====================

@app.route('/api/project-mgmt/projects', methods=['GET'])
@project_mgmt_role_required
def get_projects_mgmt():
    """GET — List all projects."""
    try:
        projects = get_all_projects_admin()
        return jsonify({'success': True, 'projects': projects})
    except Exception as e:
        print(f"[PROJECT-MGMT] GET /api/project-mgmt/projects error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/project-mgmt/projects', methods=['POST'])
@project_mgmt_role_required
def create_project_mgmt():
    """POST — Create a new project."""
    try:
        data = request.get_json(force=True, silent=True) or {}
        p_code = data.get('project_code', '').strip()
        p_name = data.get('project_name', '').strip()
        client = data.get('client_name', '').strip()
        desc = data.get('description', '').strip()
        s_date = data.get('start_date')
        e_date = data.get('end_date')
        
        if not p_code or not p_name:
            return jsonify({'success': False, 'error': 'Project code and name are required'}), 400
            
        result = add_new_project(p_code, p_name, client, desc, s_date, e_date)
        return jsonify(result)
    except Exception as e:
        print(f"[PROJECT-MGMT] POST /api/project-mgmt/projects error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/project-mgmt/projects/<project_id>', methods=['PUT', 'POST'])
@project_mgmt_role_required
def update_project_mgmt(project_id):
    """PUT/POST — Update an existing project."""
    try:
        data = request.get_json(force=True, silent=True) or {}
        p_code = data.get('project_code', '').strip()
        p_name = data.get('project_name', '').strip()
        client = data.get('client_name', '').strip()
        desc = data.get('description', '').strip()
        s_date = data.get('start_date')
        e_date = data.get('end_date')
        is_active = data.get('is_active', True)
        
        if not p_code or not p_name:
            return jsonify({'success': False, 'error': 'Project code and name are required'}), 400
            
        result = update_project_admin(project_id, p_code, p_name, client, desc, s_date, e_date, is_active)
        return jsonify(result)
    except Exception as e:
        print(f"[PROJECT-MGMT] PUT /api/project-mgmt/projects/{project_id} error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/project-mgmt/projects/<project_id>', methods=['DELETE'])
@project_mgmt_role_required
def delete_project_mgmt(project_id):
    """DELETE — Remove a project permanently."""
    try:
        result = delete_project_admin(project_id)
        return jsonify(result)
    except Exception as e:
        print(f"[PROJECT-MGMT] DELETE /api/project-mgmt/projects/{project_id} error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/project-mgmt/employees', methods=['GET'])
@project_mgmt_role_required
def get_employees_mgmt():
    """GET — List all employees for allocation."""
    try:
        employees = get_employees_for_allocation()
        return jsonify({'success': True, 'employees': employees})
    except Exception as e:
        print(f"[PROJECT-MGMT] GET /api/project-mgmt/employees error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/project-mgmt/allocations/<project_code>', methods=['GET'])
@project_mgmt_role_required
def get_allocations_mgmt(project_code):
    """GET — List allocations for a project."""
    try:
        allocations = get_project_allocations_admin(project_code)
        return jsonify({'success': True, 'allocations': allocations})
    except Exception as e:
        print(f"[PROJECT-MGMT] GET /api/project-mgmt/allocations/{project_code} error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/project-mgmt/allocations', methods=['POST'])
@project_mgmt_role_required
def create_allocation_mgmt():
    """POST — Assign employee to project."""
    try:
        data = request.get_json(force=True, silent=True) or {}
        emp_id = data.get('emp_id')
        project_code = data.get('project_code')
        
        if not emp_id or not project_code:
            return jsonify({'success': False, 'error': 'Employee ID and project code are required'}), 400
            
        result = assign_employee_to_project_admin(emp_id, project_code)
        return jsonify(result)
    except Exception as e:
        print(f"[PROJECT-MGMT] POST /api/project-mgmt/allocations error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/project-mgmt/allocations/remove', methods=['POST'])
@project_mgmt_role_required
def remove_allocation_mgmt():
    """POST — Deactivate employee allocation."""
    try:
        data = request.get_json(force=True, silent=True) or {}
        emp_id = data.get('emp_id')
        project_code = data.get('project_code')
        
        if not emp_id or not project_code:
            return jsonify({'success': False, 'error': 'Employee ID and project code are required'}), 400
            
        result = remove_employee_from_project_admin(emp_id, project_code)
        return jsonify(result)
    except Exception as e:
        print(f"[PROJECT-MGMT] POST /api/project-mgmt/allocations/remove error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/project-mgmt/allocations/details', methods=['POST'])
@project_mgmt_role_required
def update_allocation_details_mgmt():
    """POST — Update allocation details (start date, end date, percentage, role)."""
    try:
        data = request.get_json(force=True, silent=True) or {}
        emp_id = data.get('emp_id')
        project_code = data.get('project_code')
        start_date = data.get('allocation_start_date')
        end_date = data.get('allocation_end_date')
        percentage = data.get('allocation_percentage')
        role_in_project = data.get('role_in_project', 'Data Engineer')  # Default to Data Engineer
        
        print(f"[PROJECT-MGMT] Received data: emp_id={emp_id}, project_code={project_code}, start_date={start_date}, end_date={end_date}, percentage={percentage}, role={role_in_project}")
        
        if not emp_id or not project_code:
            return jsonify({'success': False, 'error': 'Employee ID and project code are required'}), 400
            
        # Convert percentage to integer if provided since the column is int type
        if percentage is not None:
            try:
                percentage = int(percentage)
            except (ValueError, TypeError):
                return jsonify({'success': False, 'error': 'Percentage must be a valid number'}), 400
                
            if not (1 <= percentage <= 100):
                return jsonify({'success': False, 'error': 'Percentage must be between 1 and 100'}), 400
            
        from db_connection import update_allocation_details_admin
        result = update_allocation_details_admin(emp_id, project_code, start_date, end_date, percentage, role_in_project)
        return jsonify(result)
    except Exception as e:
        print(f"[PROJECT-MGMT] POST /api/project-mgmt/allocations/details error: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== EXPENSE POLICY ENDPOINTS ====================

@app.route('/api/policy/expense-categories', methods=['GET'])
@login_required
def get_expense_categories():
    conn = None; cursor = None
    try:
        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        cursor.execute("SELECT category_id, category_name, quarterly_limit, is_employee_expense, requires_description, is_active FROM expense_categories ORDER BY category_name")
        rows = cursor.fetchall()
        cols = [d[0] for d in cursor.description]
        categories = []
        for row in rows:
            c = dict(zip(cols, row))
            for f in ('is_employee_expense', 'requires_description', 'is_active'):
                c[f] = bool(c[f]) if c[f] is not None else False
            c['quarterly_limit'] = float(c['quarterly_limit']) if c['quarterly_limit'] is not None else None
            categories.append(c)
        return jsonify({'success': True, 'categories': categories})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass


@app.route('/api/policy/expense-categories', methods=['POST'])
@admin_required
def create_expense_category():
    conn = None; cursor = None
    try:
        data = request.get_json(force=True, silent=True) or {}
        name = data.get('category_name', '').strip()
        if not name:
            return jsonify({'success': False, 'error': 'category_name is required'}), 400
        quarterly_limit      = data.get('quarterly_limit')
        is_employee_expense  = 1 if data.get('is_employee_expense', True)  else 0
        requires_description = 1 if data.get('requires_description', False) else 0
        is_active            = 1 if data.get('is_active', True)             else 0
        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO expense_categories (category_name, quarterly_limit, is_employee_expense, requires_description, is_active) VALUES (?, ?, ?, ?, ?)",
            (name, quarterly_limit, is_employee_expense, requires_description, is_active)
        )
        conn.commit()
        cursor.execute("SELECT @@IDENTITY")
        new_id = int(cursor.fetchone()[0])
        return jsonify({'success': True, 'category_id': new_id})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass


@app.route('/api/policy/expense-categories/<int:category_id>', methods=['PUT'])
@admin_required
def update_expense_category(category_id):
    conn = None; cursor = None
    try:
        data = request.get_json(force=True, silent=True) or {}
        name = data.get('category_name', '').strip()
        if not name:
            return jsonify({'success': False, 'error': 'category_name is required'}), 400
        quarterly_limit      = data.get('quarterly_limit')
        is_employee_expense  = 1 if data.get('is_employee_expense', True)  else 0
        requires_description = 1 if data.get('requires_description', False) else 0
        is_active            = 1 if data.get('is_active', True)             else 0
        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        cursor.execute(
            "UPDATE expense_categories SET category_name=?, quarterly_limit=?, is_employee_expense=?, requires_description=?, is_active=? WHERE category_id=?",
            (name, quarterly_limit, is_employee_expense, requires_description, is_active, category_id)
        )
        conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass


@app.route('/api/policy/expense-categories/<int:category_id>', methods=['DELETE'])
@admin_required
def delete_expense_category(category_id):
    conn = None; cursor = None
    try:
        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        cursor.execute("DELETE FROM expense_categories WHERE category_id = ?", (category_id,))
        conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass


# ==================== LEAVE TYPE ENDPOINTS ====================

@app.route('/api/policy/leave-types', methods=['GET'])
@admin_required
def get_leave_types():
    conn = None; cursor = None
    try:
        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        cursor.execute("SELECT leave_type_id, leave_code, leave_name, description, is_active, created_date FROM leave_types ORDER BY leave_name")
        rows = cursor.fetchall()
        cols = [d[0] for d in cursor.description]
        types = []
        for row in rows:
            t = dict(zip(cols, row))
            t['is_active'] = bool(t['is_active'])
            if t['created_date']: t['created_date'] = t['created_date'].isoformat()
            types.append(t)
        return jsonify({'success': True, 'types': types})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass


@app.route('/api/policy/leave-types', methods=['POST'])
@admin_required
def create_leave_type():
    conn = None; cursor = None
    try:
        data = request.get_json(force=True, silent=True) or {}
        code = data.get('leave_code', '').strip().upper()
        name = data.get('leave_name', '').strip()
        desc = data.get('description', '').strip() or None
        is_active = 1 if data.get('is_active', True) else 0

        if not code or not name:
            return jsonify({'success': False, 'error': 'leave_code and leave_name are required'}), 400

        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        # Check for existing code
        cursor.execute("SELECT 1 FROM leave_types WHERE leave_code = ?", (code,))
        if cursor.fetchone():
            return jsonify({'success': False, 'error': f'Leave code {code} already exists'}), 400

        cursor.execute(
            "INSERT INTO leave_types (leave_code, leave_name, description, is_active, created_date) VALUES (?, ?, ?, ?, GETDATE())",
            (code, name, desc, is_active)
        )
        conn.commit()
        cursor.execute("SELECT @@IDENTITY")
        new_id = int(cursor.fetchone()[0])
        return jsonify({'success': True, 'leave_type_id': new_id})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass


@app.route('/api/policy/leave-types/<int:type_id>', methods=['PUT'])
@admin_required
def update_leave_type(type_id):
    conn = None; cursor = None
    try:
        data = request.get_json(force=True, silent=True) or {}
        code = data.get('leave_code', '').strip().upper()
        name = data.get('leave_name', '').strip()
        desc = data.get('description', '').strip() or None
        is_active = 1 if data.get('is_active', True) else 0

        if not code or not name:
            return jsonify({'success': False, 'error': 'leave_code and leave_name are required'}), 400

        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        # Check for existing code (excluding self)
        cursor.execute("SELECT 1 FROM leave_types WHERE leave_code = ? AND leave_type_id != ?", (code, type_id))
        if cursor.fetchone():
            return jsonify({'success': False, 'error': f'Leave code {code} already exists for another leave type'}), 400

        cursor.execute(
            "UPDATE leave_types SET leave_code=?, leave_name=?, description=?, is_active=? WHERE leave_type_id=?",
            (code, name, desc, is_active, type_id)
        )
        conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass


@app.route('/api/policy/leave-types/<int:type_id>', methods=['DELETE'])
@admin_required
def delete_leave_type(type_id):
    conn = None; cursor = None
    try:
        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        cursor.execute("DELETE FROM leave_types WHERE leave_type_id = ?", (type_id,))
        conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass

# ==================== LEAVE POLICY RULES ENDPOINTS ====================

@app.route('/api/policy/leave', methods=['GET'])
@login_required
def get_leave_policies():
    conn = None; cursor = None
    try:
        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        cursor.execute("""
            SELECT p.policy_id, p.leave_type_id, p.leaves_per_year, p.max_continuous_days,
                   p.max_days_per_request, p.min_advance_notice_days, p.allow_carry_forward,
                   p.carry_forward_limit, p.allow_half_day, p.medical_proof_required,
                   p.approval_required, p.gender_applicable, p.max_usage_in_lifetime,
                   p.accrual_type, p.accrual_rate, p.effective_from, p.effective_to,
                   p.is_active, p.created_date, p.updated_date,
                   lt.leave_code, lt.leave_name
            FROM leave_policy p
            LEFT JOIN leave_types lt ON p.leave_type_id = lt.leave_type_id
            ORDER BY lt.leave_name
        """)
        rows = cursor.fetchall()
        cols = [d[0] for d in cursor.description]
        policies = []
        for row in rows:
            r = dict(zip(cols, row))
            for f in ('allow_carry_forward', 'allow_half_day', 'medical_proof_required', 'approval_required', 'is_active'):
                r[f] = bool(r[f]) if r[f] is not None else False
            for f in ('accrual_rate',):
                r[f] = float(r[f]) if r[f] is not None else None
            for f in ('effective_from', 'effective_to', 'created_date', 'updated_date'):
                if r[f]: r[f] = r[f].isoformat()
            policies.append(r)
        return jsonify({'success': True, 'policies': policies})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass


@app.route('/api/policy/leave', methods=['POST'])
@admin_required
def create_leave_policy():
    conn = None; cursor = None
    try:
        data = request.get_json(force=True, silent=True) or {}
        leave_type_id = data.get('leave_type_id')
        if not leave_type_id:
            return jsonify({'success': False, 'error': 'leave_type_id is required'}), 400

        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO leave_policy (
                leave_type_id, leaves_per_year, max_continuous_days, max_days_per_request,
                min_advance_notice_days, allow_carry_forward, carry_forward_limit,
                allow_half_day, medical_proof_required, approval_required, gender_applicable,
                max_usage_in_lifetime, accrual_type, accrual_rate, effective_from, effective_to,
                is_active, created_date
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, GETDATE())
        """, (
            leave_type_id,
            data.get('leaves_per_year'),
            data.get('max_continuous_days'),
            data.get('max_days_per_request'),
            data.get('min_advance_notice_days'),
            1 if data.get('allow_carry_forward', False) else 0,
            data.get('carry_forward_limit'),
            1 if data.get('allow_half_day', False) else 0,
            1 if data.get('medical_proof_required', False) else 0,
            1 if data.get('approval_required', True) else 0,
            data.get('gender_applicable', 'All'),
            data.get('max_usage_in_lifetime'),
            data.get('accrual_type'),
            data.get('accrual_rate'),
            data.get('effective_from'),
            data.get('effective_to'),
            1 if data.get('is_active', True) else 0
        ))
        conn.commit()
        cursor.execute("SELECT @@IDENTITY")
        row = cursor.fetchone()
        new_id = int(row[0]) if row else 0
        return jsonify({'success': True, 'policy_id': new_id})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass


@app.route('/api/policy/leave/<int:policy_id>', methods=['PUT'])
@admin_required
def update_leave_policy(policy_id):
    conn = None; cursor = None
    try:
        data = request.get_json(force=True, silent=True) or {}
        leave_type_id = data.get('leave_type_id')
        if not leave_type_id:
            return jsonify({'success': False, 'error': 'leave_type_id is required'}), 400

        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        
        cursor.execute("""
            UPDATE leave_policy SET
                leave_type_id=?, leaves_per_year=?, max_continuous_days=?, max_days_per_request=?,
                min_advance_notice_days=?, allow_carry_forward=?, carry_forward_limit=?,
                allow_half_day=?, medical_proof_required=?, approval_required=?, gender_applicable=?,
                max_usage_in_lifetime=?, accrual_type=?, accrual_rate=?, effective_from=?, effective_to=?,
                is_active=?, updated_date=GETDATE()
            WHERE policy_id=?
        """, (
            leave_type_id,
            data.get('leaves_per_year'),
            data.get('max_continuous_days'),
            data.get('max_days_per_request'),
            data.get('min_advance_notice_days'),
            1 if data.get('allow_carry_forward', False) else 0,
            data.get('carry_forward_limit'),
            1 if data.get('allow_half_day', False) else 0,
            1 if data.get('medical_proof_required', False) else 0,
            1 if data.get('approval_required', True) else 0,
            data.get('gender_applicable', 'All'),
            data.get('max_usage_in_lifetime'),
            data.get('accrual_type'),
            data.get('accrual_rate'),
            data.get('effective_from'),
            data.get('effective_to'),
            1 if data.get('is_active', True) else 0,
            policy_id
        ))
        conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass


@app.route('/api/policy/leave/<int:policy_id>', methods=['DELETE'])
@admin_required
def delete_leave_policy(policy_id):
    conn = None; cursor = None
    try:
        from db_connection import get_connection
        conn = get_connection(); cursor = conn.cursor()
        cursor.execute("DELETE FROM leave_policy WHERE policy_id = ?", (policy_id,))
        conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            if cursor: cursor.close()
            if conn: conn.close()
        except: pass



# ==================== APPLY LEAVE (NEW SCHEMA) ROUTES ====================

@app.route('/api/apply-leave/form-data', methods=['GET'])
@login_required
def get_apply_leave_form_data():
    print("[APPLY-LEAVE] Fetching form data...")
    """
    Fetches leave types and current user's manager info.
    """
    try:
        emp_no = session.get('emp_no')
        if not emp_no:
            return jsonify({'success': False, 'error': 'Not logged in'}), 401
            
        leave_types = get_leave_types_list(emp_no)
        manager_info = get_manager_info_for_employee(emp_no)
        
        # Fetch company holidays
        from db_connection import get_holidays
        company_holidays, optional_holidays = get_holidays()
        
        return jsonify({
            'success': True,
            'leave_types': leave_types,
            'manager_info': manager_info,
            'company_holidays': company_holidays,
            'optional_holidays': optional_holidays
        })
    except Exception as e:
        logger.error(f"[APPLY-LEAVE] Error fetching form data: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/apply-leave/submit', methods=['POST'])
@login_required
def submit_apply_leave():
    print("[APPLY-LEAVE] Submission received!")
    """
    Submits a leave application and triggers email to manager.
    """
    try:
        emp_no = session.get('emp_no')
        emp_name = session.get('emp_name')
        
        if not emp_no:
            return jsonify({'success': False, 'error': 'Not logged in'}), 401
        
        # Handle multipart form data for file upload
        leave_type_id = request.form.get('leave_type_id')
        date_from = request.form.get('date_from')
        date_to = request.form.get('date_to')
        no_of_days = request.form.get('no_of_days')
        day_type = request.form.get('day_type', 'Full Day')
        reason = request.form.get('reason')
        
        # Handle file upload
        document_url = None
        if 'supporting_document' in request.files:
            file = request.files['supporting_document']
            if file and file.filename:
                try:
                    from azure.storage.blob import BlobServiceClient
                    import os
                    from datetime import datetime
                    
                    connection_string = os.getenv('AZURE_STORAGE_CONNECTION_STRING')
                    container_name = os.getenv('AZURE_STORAGE_CONTAINER_NAME')
                    
                    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
                    container_client = blob_service_client.get_container_client(container_name)
                    
                    # Create unique blob name
                    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                    blob_name = f"leave_documents/{emp_no}/{timestamp}_{file.filename}"
                    
                    blob_client = container_client.get_blob_client(blob_name)
                    blob_client.upload_blob(file.read(), overwrite=True)
                    
                    document_url = blob_client.url
                    print(f"[APPLY-LEAVE] Document uploaded: {document_url}")
                except Exception as upload_err:
                    logger.error(f"[APPLY-LEAVE] File upload failed: {upload_err}")
        
        if not all([leave_type_id, date_from, date_to, no_of_days, reason]):
            return jsonify({'success': False, 'error': 'Missing required fields'}), 400
        
        # Convert day_type to half_day_flag and session_flag
        half_day_flag = day_type in ['First Half', 'Second Half']
        session_flag = 'FH' if day_type == 'First Half' else ('SH' if day_type == 'Second Half' else None)
        
        # Enforce Leave Validation Constraints (Overlaps, Days Calculation, Balance)
        try:
            from db_connection import get_connection, get_holidays
            from datetime import datetime, timedelta
            
            val_c = get_connection()
            val_cur = val_c.cursor()
            
            # 1. Overlap Check
            val_cur.execute("""
                SELECT application_id FROM leave_applications_details
                WHERE emp_no = ? AND status NOT IN ('Rejected', 'Cancelled')
                AND ((date_from <= ? AND date_to >= ?)
                  OR (date_from <= ? AND date_to >= ?)
                  OR (date_from >= ? AND date_to <= ?))
            """, (emp_no, date_to, date_from, date_from, date_to, date_from, date_to))
            if val_cur.fetchone():
                val_cur.close()
                val_c.close()
                return jsonify({'success': False, 'error': 'Leave application overlaps with an existing request.'}), 400
            
            # 2. Working days calculation (skipping weekends and company holidays)
            company_holidays, optional_holidays = get_holidays()
            
            start_dt = datetime.strptime(date_from, "%Y-%m-%d").date()
            end_dt = datetime.strptime(date_to, "%Y-%m-%d").date()
            
            if end_dt < start_dt:
                val_cur.close()
                val_c.close()
                return jsonify({'success': False, 'error': 'Invalid date range.'}), 400
            
            actual_days = 0.0
            curr_dt = start_dt
            while curr_dt <= end_dt:
                if curr_dt.weekday() < 5:  # Mon-Fri
                    dt_str = curr_dt.strftime("%Y-%m-%d")
                    # Only mandatory company holidays restrict standard working days
                    if dt_str not in company_holidays:
                        actual_days += 1.0
                curr_dt += timedelta(days=1)
                
            if half_day_flag and actual_days > 0:
                actual_days = 0.5
                
            if actual_days == 0:
                val_cur.close()
                val_c.close()
                return jsonify({'success': False, 'error': 'Selected date range contains only weekends or company holidays.'}), 400
                
            no_of_days = actual_days  # Override with backend-computed secure number
            
            # 3. Sufficient Balance Check
            val_cur.execute("""
                SELECT ISNULL(allocated_leaves, 0) + ISNULL(carry_forward_leaves, 0) - ISNULL(used_leaves, 0) AS balance
                FROM employee_leave_balance
                WHERE emp_no = ? AND leave_type_id = ?
            """, (emp_no, leave_type_id))
            bal_row = val_cur.fetchone()
            if not bal_row or float(bal_row[0]) < actual_days:
                val_cur.close()
                val_c.close()
                return jsonify({'success': False, 'error': f'Insufficient leave balance. You are requesting {actual_days} business days.'}), 400
                
            val_cur.close()
            val_c.close()
            
        except Exception as eval_err:
            print(f"[LEAVE VALIDATION] Error: {eval_err}")
            import traceback
            traceback.print_exc()
            return jsonify({'success': False, 'error': 'System error while validating leave request.'}), 500
        
        # Enforce Leave Policy Rules
        try:
            from db_connection import get_connection
            from datetime import datetime
            
            c = get_connection()
            cur = c.cursor()
            
            # Get employee gender
            cur.execute("SELECT COALESCE(emp_gender, 'All') FROM employee_leave_summary WHERE CAST(emp_no AS NVARCHAR) = ?", (emp_no,))
            gr = cur.fetchone()
            emp_gender = gr[0] if gr else 'All'
            
            # Get policy for this leave type
            cur.execute("""
                SELECT max_days_per_request, max_continuous_days, min_advance_notice_days, 
                       allow_half_day, medical_proof_required
                FROM leave_policy
                WHERE leave_type_id = ? AND is_active = 1
                AND (gender_applicable IS NULL OR gender_applicable = 'All' OR gender_applicable = ?)
            """, (leave_type_id, emp_gender))
            
            policy = cur.fetchone()
            cur.close()
            c.close()
            
            if policy:
                max_days = policy[0]
                max_cont = policy[1]
                min_notice = policy[2]
                allow_half_policy = bool(policy[3])
                proof_req = bool(policy[4])
                
                float_days = float(no_of_days)
                
                if max_days is not None and float_days > max_days:
                    return jsonify({'success': False, 'error': f'Maximum {max_days} days allowed per request for this leave.'}), 400
                
                if max_cont is not None and float_days > max_cont:
                    # Approximation: here we just check if the request itself exceeds max_continuous_days
                    # A stricter check would query existing adjacent leaves, but this follows basic intent
                    if float_days > max_cont:
                        return jsonify({'success': False, 'error': f'Maximum {max_cont} continuous days allowed for this leave.'}), 400
                
                if min_notice:
                    # Calculate difference in days from today to date_from
                    start_date = datetime.strptime(date_from, "%Y-%m-%d").date()
                    today = datetime.now().date()
                    days_notice = (start_date - today).days
                    if days_notice < min_notice:
                        return jsonify({'success': False, 'error': f'Minimum {min_notice} days advance notice required for this leave.'}), 400
                
                if half_day_flag and not allow_half_policy:
                    return jsonify({'success': False, 'error': 'Half day is not allowed for this leave type.'}), 400
                
                if proof_req and not document_url:
                    return jsonify({'success': False, 'error': 'Supporting document is required for this leave type.'}), 400
                    
        except Exception as e:
            print(f"[POLICY CHECK] Error checking policy: {str(e)}")
            import traceback
            traceback.print_exc()
            # If policy check fails due to DB error, we can choose to block or let it pass.
            # Letting it pass to avoid blocking employees if policy table has an issue.

        
        # Submit to DB
        app_id = submit_leave_application_v2(
            emp_no, leave_type_id, date_from, date_to,
            no_of_days, half_day_flag, session_flag, reason, document_url
        )
        
        if not app_id:
            return jsonify({'success': False, 'error': 'Failed to save leave application'}), 500
        
        # Get manager info for email
        manager_info = get_manager_info_for_employee(emp_no)
        if manager_info and manager_info.get('manager_email'):
            leave_types = get_leave_types_list()
            leave_type_name = next((lt['leave_type_name'] for lt in leave_types if lt['leave_type_id'] == int(leave_type_id)), "Leave")
            
            approval_token = str(uuid.uuid4())
            try:
                employee_email = session.get('email', '')
                send_leave_application_email(
                    app_id=app_id,
                    emp_name=emp_name,
                    emp_no=emp_no,
                    manager=manager_info['manager_name'],
                    manager_email=manager_info['manager_email'],
                    leave_type=leave_type_name,
                    date_from=date_from,
                    date_to=date_to,
                    reason=reason,
                    remaining_leaves={}, 
                    approval_token=approval_token,
                    employee_email=employee_email
                )
            except Exception as email_err:
                logger.error(f"[APPLY-LEAVE] Email trigger failed: {email_err}")
        
        return jsonify({
            'success': True,
            'message': 'Leave application submitted successfully',
            'application_id': app_id
        })
    except Exception as e:
        logger.error(f"[APPLY-LEAVE] Error submitting leave: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

if __name__ == '__main__':

    # Create static directory if it doesn't exist
    os.makedirs('static', exist_ok=True)

    # quick sanity check: make sure the database connection works before
    # we start accepting requests.  This will raise a clear error if the
    # ODBC driver is missing or the credentials are wrong.
    try:
        from db_connection import get_connection
        conn = get_connection()
        conn.close()
        print("[DB] Connection test succeeded")
    except Exception as db_err:
        print("[DB] Connection test failed:", str(db_err))
        print("Check that the SQL Server ODBC driver is installed and the DB_* \
              environment variables are correct.")
        # exit with non-zero so the uv process reflects the failure
        import sys
        sys.exit(1)

    print("=" * 70)
    print("DataSturdy Employee Assistant - Web UI")
    print("=" * 70)
    print("\n[OK] Flask server starting...")
    print("[OK] Access the UI at: http://localhost:5000")
    print("\nFeatures:")
    print("  - Company Policies & Procedures")
    print("  - Employee Certifications")
    print("  - Leave Tracking & Balance")
    print("  - Leave Applications")
    print("\n" + "=" * 70 + "\n")

    port = int(os.environ.get('PORT', 5000))
    # Use socketio.run() instead of app.run() to enable WebSocket support
    socketio.run(app, debug=True, host='0.0.0.0', port=port, allow_unsafe_werkzeug=True)

