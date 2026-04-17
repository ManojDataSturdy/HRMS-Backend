import logging
from db_connection import get_connection

# ==================== TIMESHEET FUNCTIONS ====================

# configure logger
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def get_timesheet_projects(emp_no):
    """
    Fetches the projects assigned to an employee for timesheet entry.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        select_query = """
        SELECT p.project_id, p.project_name, p.project_code, p.client_name
        FROM projects p
        JOIN employee_projects ep ON p.project_code = ep.project_code
        WHERE ep.emp_id = ? AND ep.is_active = TRUE AND p.is_active = TRUE
        ORDER BY p.project_name ASC
        """

        cursor.execute(select_query, (emp_no,))
        rows = cursor.fetchall()

        projects = []
        for row in rows:
            projects.append({
                'project_id': str(row[0]),
                'project_name': row[1],
                'project_code': row[2],
                'client_name': row[3]
            })

        return projects
    except Exception as e:
        logger.error(f"Error fetching timesheet projects for {emp_no}: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def get_timesheet_holidays():
    """
    Fetches all holidays for timesheet blocking functionality.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        select_query = """
        SELECT holiday_date, holiday_name, is_optional
        FROM holidays
        ORDER BY holiday_date ASC
        """

        cursor.execute(select_query)
        rows = cursor.fetchall()

        holidays = []
        for row in rows:
            date_val = row[0]
            if hasattr(date_val, 'strftime'):
                date_val = date_val.strftime('%Y-%m-%d')
            holidays.append({
                'date': str(date_val),
                'name': row[1],
                'is_optional': bool(row[2]) if row[2] is not None else False
            })

        return holidays
    except Exception as e:
        logger.error(f"Error fetching timesheet holidays: {e}")
        return []
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def get_monthly_timesheet(emp_no, year, month):
    """
    Gets daily aggregates of hours logged in a specific month.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        select_query = """
        SELECT work_date, SUM(hours_spent) as total_hours, MAX(status) as status
        FROM daily_timesheets
        WHERE emp_id = ?
          AND YEAR(work_date) = ?
          AND MONTH(work_date) = ?
        GROUP BY work_date
        """

        cursor.execute(select_query, (emp_no, year, month))
        rows = cursor.fetchall()

        days = {}
        for row in rows:
            date_val = row[0]
            if hasattr(date_val, 'strftime'):
                date_str = date_val.strftime('%Y-%m-%d')
            else:
                date_str = str(date_val)

            days[date_str] = {
                'total_hours': float(row[1]) if row[1] is not None else 0,
                'status': row[2] or 'draft'
            }

        return days
    except Exception as e:
        logger.error(f"Error fetching monthly timesheet for {emp_no}: {e}")
        return {}
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def get_daily_timesheet(emp_no, target_date):
    """
    Gets specific timesheet entries for a single day.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        select_query = """
        SELECT t.timesheet_id, t.project_id, p.project_name, t.hours_spent, t.task_description, t.status
        FROM daily_timesheets t
        JOIN projects p ON t.project_id = p.project_id
        WHERE t.emp_id = ? AND t.work_date = ?
        """

        cursor.execute(select_query, (emp_no, target_date))
        rows = cursor.fetchall()

        entries = []
        overall_status = 'draft'

        for row in rows:
            entries.append({
                'timesheet_id': str(row[0]),
                'project_id': str(row[1]),
                'project_name': row[2],
                'hours_spent': float(row[3]) if row[3] is not None else 0,
                'task_description': row[4] or '',
            })
            if row[5]:
                overall_status = row[5]

        return {'entries': entries, 'status': overall_status}
    except Exception as e:
        logger.error(f"Error fetching daily timesheet for {emp_no} on {target_date}: {e}")
        return {'entries': [], 'status': 'draft'}
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


def save_time_entries(emp_no, work_date, entries):
    """
    Saves an array of time entries for a given date.
    Replaces any existing entries for that date and employee.
    """
    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # 1. Delete existing entries for this user & day
        delete_query = "DELETE FROM daily_timesheets WHERE emp_id = ? AND work_date = ?"
        cursor.execute(delete_query, (emp_no, work_date))

        inserted = 0
        # 2. Insert new entries
        if entries:
            insert_query = """
            INSERT INTO daily_timesheets (timesheet_id, emp_id, project_id, work_date, hours_spent, task_description, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, GETDATE())
            """

            for entry in entries:
                import uuid
                new_id = str(uuid.uuid4())
                cursor.execute(insert_query, (
                    new_id,
                    emp_no,
                    entry.get('project_id'),
                    work_date,
                    float(entry.get('hours_spent', 0)),
                    entry.get('task_description', ''),
                    'submitted'  # or draft depending on payload
                ))
                inserted += 1

        conn.commit()
        return inserted
    except Exception as e:
        logger.error(f"Error saving time entries for {emp_no} on {work_date}: {e}")
        if conn: conn.rollback()
        return 0
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

 


def get_timesheet_summary(emp_no):
    """
    Get timesheet summary for an employee from [dbo].[daily_timesheets] table
    
    Returns:
    - total_hours_week: Total hours logged this week
    - total_hours_month: Total hours logged this month
    - days_submitted_week: Number of days submitted this week
    - days_submitted_month: Number of days submitted this month
    - pending_days: Number of days with draft status
    - current_week_start: Start date of current week (YYYY-MM-DD)
    - current_week_end: End date of current week (YYYY-MM-DD)
    """
    conn = None
    cursor = None
    try:
        from datetime import datetime, timedelta
        
        conn = get_connection()
        cursor = conn.cursor()
        
        # Get current date and calculate week/month boundaries
        today = datetime.now().date()
        
        # Calculate week start (Sunday) and end (Saturday)
        days_since_sunday = (today.weekday() + 1) % 7
        week_start = today - timedelta(days=days_since_sunday)
        week_end = week_start + timedelta(days=6)
        
        # Calculate month start and end
        month_start = today.replace(day=1)
        if today.month == 12:
            month_end = today.replace(year=today.year + 1, month=1, day=1) - timedelta(days=1)
        else:
            month_end = today.replace(month=today.month + 1, day=1) - timedelta(days=1)
        
        # Query for weekly summary
        cursor.execute("""
            SELECT 
                ISNULL(SUM(hours_spent), 0) as total_hours,
                COUNT(DISTINCT work_date) as days_count
            FROM [dbo].[daily_timesheets]
            WHERE emp_id = ?
                AND work_date BETWEEN ? AND ?
                AND status = 'submitted'
        """, (emp_no, week_start, week_end))
        
        week_row = cursor.fetchone()
        total_hours_week = float(week_row[0]) if week_row else 0
        days_submitted_week = int(week_row[1]) if week_row else 0
        
        # Query for monthly summary
        cursor.execute("""
            SELECT 
                ISNULL(SUM(hours_spent), 0) as total_hours,
                COUNT(DISTINCT work_date) as days_count
            FROM [dbo].[daily_timesheets]
            WHERE emp_id = ?
                AND work_date BETWEEN ? AND ?
                AND status = 'submitted'
        """, (emp_no, month_start, month_end))
        
        month_row = cursor.fetchone()
        total_hours_month = float(month_row[0]) if month_row else 0
        days_submitted_month = int(month_row[1]) if month_row else 0
        
        # Query for pending days
        cursor.execute("""
            SELECT COUNT(DISTINCT work_date) as pending_count
            FROM [dbo].[daily_timesheets]
            WHERE emp_id = ?
                AND status = 'draft'
                AND work_date <= ?
        """, (emp_no, today))
        
        pending_row = cursor.fetchone()
        pending_days = int(pending_row[0]) if pending_row else 0
        
        return {
            "total_hours_week": total_hours_week,
            "total_hours_month": total_hours_month,
            "days_submitted_week": days_submitted_week,
            "days_submitted_month": days_submitted_month,
            "pending_days": pending_days,
            "current_week_start": week_start.strftime("%Y-%m-%d"),
            "current_week_end": week_end.strftime("%Y-%m-%d")
        }
        
    except Exception as e:
        logger.error(f"Error fetching timesheet summary for {emp_no}: {e}")
        return None
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()
