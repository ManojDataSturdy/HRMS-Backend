import pyodbc
import os
import sys
from dotenv import load_dotenv

# Add current directory to path so we can import db_connection
sys.path.append(os.getcwd())
try:
    from db_connection import get_connection
except ImportError:
    print("Could not import get_connection from db_connection. Ensure you are in the backend directory.")
    sys.exit(1)

def migrate():
    conn = None
    cursor = None
    try:
        print("Connecting to database...")
        conn = get_connection()
        cursor = conn.cursor()

        # 1. Ensure leave_types exists
        print("Ensuring leave_types table exists...")
        cursor.execute("""
            IF OBJECT_ID('leave_types', 'U') IS NULL
            BEGIN
                CREATE TABLE leave_types (
                    leave_type_id INT IDENTITY(1,1) PRIMARY KEY,
                    leave_code VARCHAR(10) NOT NULL UNIQUE,
                    leave_name VARCHAR(100) NOT NULL,
                    description NVARCHAR(MAX),
                    is_active BIT DEFAULT 1,
                    created_date DATETIME DEFAULT GETDATE()
                );
            END
        """)

        # 2. Create leave_policy_configurations (specific name to avoid conflicts)
        print("Creating leave_policy_configurations table...")
        cursor.execute("""
            IF OBJECT_ID('leave_policy_configurations', 'U') IS NULL
            BEGIN
                CREATE TABLE leave_policy_configurations (
                    policy_id INT IDENTITY(1,1) PRIMARY KEY,
                    leave_type_id INT NOT NULL,
                    leaves_per_year INT NULL,
                    max_continuous_days INT NULL,
                    notice_period_days INT NULL,
                    carry_forward_limit INT NULL,
                    accrual_method NVARCHAR(50) NULL,
                    gender_applicability NVARCHAR(10) DEFAULT 'All',
                    is_active BIT DEFAULT 1,
                    created_date DATETIME DEFAULT GETDATE(),
                    updated_date DATETIME DEFAULT GETDATE(),
                    CONSTRAINT FK_LPC_LeaveType FOREIGN KEY (leave_type_id) REFERENCES leave_types(leave_type_id)
                );
            END
        """)

        # 3. Ensure expense_categories exists
        print("Ensuring expense_categories table exists...")
        cursor.execute("""
            IF OBJECT_ID('expense_categories', 'U') IS NULL
            BEGIN
                CREATE TABLE expense_categories (
                    category_id INT IDENTITY(1,1) PRIMARY KEY,
                    category_name VARCHAR(100) NOT NULL,
                    quarterly_limit DECIMAL(10,2) NULL,
                    is_employee_expense BIT DEFAULT 1,
                    requires_description BIT DEFAULT 0,
                    is_active BIT DEFAULT 1,
                    created_date DATETIME DEFAULT GETDATE()
                );
            END
        """)

        conn.commit()

        # 4. Seed leave_types
        print("Seeding leave_types...")
        leave_types_data = [
            ('CL', 'Casual Leave', 'Leave for personal reasons'),
            ('SL', 'Sick Leave', 'Leave for medical reasons'),
            ('EL', 'Earned Leave', 'Privilege/Earned leave'),
            ('OH', 'Optional Holiday', 'Festival or optional holiday'),
            ('ML', 'Maternity Leave', 'Leave for child birth (Female employees)'),
            ('PL_PAT', 'Paternity Leave', 'Leave for child birth (Male employees)')
        ]
        
        for code, name, desc in leave_types_data:
            cursor.execute("SELECT 1 FROM leave_types WHERE leave_code = ?", (code,))
            if not cursor.fetchone():
                cursor.execute("INSERT INTO leave_types (leave_code, leave_name, description) VALUES (?, ?, ?)", (code, name, desc))

        conn.commit()

        # 5. Seed leave_policy_configurations
        print("Seeding leave_policy_configurations...")
        cursor.execute("SELECT leave_code, leave_type_id FROM leave_types")
        type_map = {row[0]: row[1] for row in cursor.fetchall()}

        # Map policies to IDs
        policies_data = [
            (type_map.get('CL'), 12, 3, 7, 0, 'Yearly', 'All'),
            (type_map.get('SL'), 12, 3, 0, 0, 'Yearly', 'All'),
            (type_map.get('EL'), 20, 10, 15, 45, 'Accrual', 'All'),
            (type_map.get('OH'), 2, 1, 15, 0, 'Yearly', 'All'),
            (type_map.get('ML'), 182, 182, 30, 0, 'Fixed', 'Female'),
            (type_map.get('PL_PAT'), 15, 15, 15, 0, 'Fixed', 'Male')
        ]

        for type_id, lp_year, max_c, notice, carry, accrual, gender in policies_data:
            if type_id is None: continue
            cursor.execute("SELECT 1 FROM leave_policy_configurations WHERE leave_type_id = ?", (type_id,))
            if not cursor.fetchone():
                cursor.execute("""
                    INSERT INTO leave_policy_configurations 
                    (leave_type_id, leaves_per_year, max_continuous_days, notice_period_days, carry_forward_limit, accrual_method, gender_applicability)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (type_id, lp_year, max_c, notice, carry, accrual, gender))

        conn.commit()

        # 6. Seed expense_categories
        print("Seeding expense_categories...")
        expense_data = [
            ('Local Conveyance', 5000, 1, 1),
            ('Mobile/Internet', 3000, 1, 0),
            ('Office Supplies', 10000, 0, 1),
            ('Travel & Accommodation', None, 1, 1),
            ('Training & Certification', 15000, 1, 1)
        ]

        for name, q_limit, is_emp, req_desc in expense_data:
            cursor.execute("SELECT 1 FROM expense_categories WHERE category_name = ?", (name,))
            if not cursor.fetchone():
                cursor.execute("""
                    INSERT INTO expense_categories (category_name, quarterly_limit, is_employee_expense, requires_description)
                    VALUES (?, ?, ?, ?)
                """, (name, q_limit, is_emp, req_desc))

        conn.commit()
        print("Migration and seeding complete!")

    except Exception as e:
        print(f"Error during migration: {e}")
        if conn:
            conn.rollback()
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

if __name__ == "__main__":
    migrate()
