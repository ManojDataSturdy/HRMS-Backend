import os
import uuid
import logging
import csv
import io
from datetime import datetime
from flask import request, jsonify, session, Response
from azure.storage.blob import BlobServiceClient
from db_connection import get_connection

from utils.azure_ocr import analyze_invoice

# ReportLab imports for PDF generation
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch

logger = logging.getLogger(__name__)

AZURE_STORAGE_CONNECTION_STRING = os.getenv('AZURE_STORAGE_CONNECTION_STRING')
AZURE_STORAGE_CONTAINER_NAME = os.getenv('AZURE_STORAGE_CONTAINER_NAME', 'employee-details')

def _get_blob_service_client():
    return BlobServiceClient.from_connection_string(AZURE_STORAGE_CONNECTION_STRING)

def _create_notification(cursor, emp_id, title, message, notif_type):
    try:
        cursor.execute("""
            INSERT INTO hrms.notifications (emp_id, title, message, type, is_read, created_at)
            VALUES (?, ?, ?, ?, 0, GETDATE())
        """, (emp_id, title, message, notif_type))
    except Exception as e:
        logger.warning(f"Notification creation failed: {e}")

def _get_manager_id(cursor, emp_id):
    try:
        cursor.execute("SELECT ManagerID FROM Employees_hierarchy WHERE EmpID = ?", (emp_id,))
        row = cursor.fetchone()
        return row[0] if row else None
    except Exception as e:
        logger.warning(f"Manager lookup failed: {e}")
        return None

def _log_audit(cursor, group_id, action_by, action, old_status, new_status, comment):
    try:
        # Action_by should not be null in some schemas
        author = action_by if action_by else 'SYSTEM'
        cursor.execute("""
            INSERT INTO hrms.expense_audit_logs (expense_group_id, action_by, action, previous_status, new_status, details, created_at)
            VALUES (?, ?, ?, ?, ?, ?, GETDATE())
        """, (group_id, author, action, old_status, new_status, comment))
    except Exception as e:
        logger.warning(f"Audit log failed: {e}")
        # We don't raise here because we want the main transaction to succeed

class ExpenseController:
    
    @staticmethod
    def upload_receipt():
        emp_no = session.get('emp_no')
        file = request.files.get('file')
        if not file:
            return jsonify({'success': False, 'error': 'No file uploaded'}), 400
            
        filename = f"{uuid.uuid4()}_{file.filename}"
        blob_path = f"{emp_no}/expenses/drafts/{filename}"
        
        try:
            # Read file once
            file_content = file.read()
            
            # --- Perform Local Extraction (Using OpenCV and Tesseract) ---
            extracted_data = analyze_invoice(file_content)
            
            amount = extracted_data.get('amount', 0.0) if extracted_data else 0.0
            vendor = extracted_data.get('vendor', 'Unknown') if extracted_data else "Unknown"
            category = extracted_data.get('category', 'Misc') if extracted_data else "Misc"
            extracted_date = extracted_data.get('date') if extracted_data else None
            
            blob_svc = _get_blob_service_client()
            container = blob_svc.get_container_client(AZURE_STORAGE_CONTAINER_NAME)
            container.upload_blob(name=blob_path, data=file_content, overwrite=True)
            
            conn = get_connection()
            cursor = conn.cursor()
            
            # Use extracted date if available, else GETDATE()
            raw_date = extracted_date if extracted_date else datetime.now().strftime('%Y-%m-%d')
            try:
                # Ensure it's a valid date object for the driver
                date_val = datetime.strptime(raw_date, '%Y-%m-%d').date()
            except:
                date_val = datetime.now().date()
            
            # Ensure amount is a valid float
            try:
                final_amount = float(amount)
            except:
                final_amount = 0.0

            cursor.execute("""
                INSERT INTO hrms.expense_transactions (emp_id, amount, category, document_path, status, description, date)
                OUTPUT Inserted.transaction_id
                VALUES (?, ?, ?, ?, 'DRAFT', ?, ?)
            """, (emp_no, final_amount, category, blob_path, vendor, date_val))
            tx_id = cursor.fetchone()[0]
            conn.commit()
            
            # Create a return object that matches what the frontend expects for editing
            metadata = {
                "id": int(tx_id),
                "amount": amount,
                "category": category,
                "vendor_name": vendor,
                "expense_date": date_val.strftime('%Y-%m-%d') if hasattr(date_val, 'strftime') else str(date_val),
                "date": date_val.strftime('%Y-%m-%d') if hasattr(date_val, 'strftime') else str(date_val),
                "receipt_url": f"{request.host_url}api/expenses/view/{blob_path}",
                "document_path": f"{request.host_url}api/expenses/view/{blob_path}"
            }

            return jsonify({
                'success': True,
                'transaction_id': int(tx_id),
                'blob_url': blob_path,
                'extracted_data': metadata,
                'message': 'Receipt uploaded and auto-filled'
            })
        except Exception as e:
            logger.error(f"Upload error: {e}")
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def get_my_drafts():
        emp_no = session.get('emp_no')
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT transaction_id, amount, category, document_path, description, status, date, rejection_remarks
            FROM hrms.expense_transactions 
            WHERE emp_id = ? AND (status = 'DRAFT' OR (status = 'REJECTED' AND expense_id IS NULL))
        """, (emp_no,))
        rows = cursor.fetchall()
        drafts = []
        for row in rows:
            d = dict(zip(['id', 'amount', 'category', 'receipt_url', 'vendor_name', 'status', 'expense_date', 'rejection_remarks'], row))
            if d['receipt_url']:
                d['receipt_url'] = f"{request.host_url}api/expenses/view/{d['receipt_url']}"
            if d['expense_date']:
                if hasattr(d['expense_date'], 'strftime'):
                    d['expense_date'] = d['expense_date'].strftime('%Y-%m-%d')
                else:
                    d['expense_date'] = str(d['expense_date']).split('T')[0]
            drafts.append(d)
        return jsonify({'success': True, 'drafts': drafts})

    @staticmethod
    def view_blob(blob_path):
        try:
            blob_svc = _get_blob_service_client()
            container = blob_svc.get_container_client(AZURE_STORAGE_CONTAINER_NAME)
            blob_client = container.get_blob_client(blob_path)
            
            stream = blob_client.download_blob()
            data = stream.readall()
            
            from flask import Response
            mimetype = 'application/pdf' if blob_path.lower().endswith('.pdf') else 'image/png'
            return Response(data, mimetype=mimetype)
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 404

    @staticmethod
    def get_my_claims():
        emp_no = session.get('emp_no')
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, title, status, created_at, 
            COALESCE(manager_remarks, (SELECT TOP 1 details FROM hrms.expense_audit_logs WHERE expense_group_id = hrms.expense_groups.id AND action LIKE 'MANAGER_%' ORDER BY created_at DESC)) as manager_remarks
            FROM hrms.expense_groups 
            WHERE emp_id = ? ORDER BY created_at DESC
        """, (emp_no,))
        rows = cursor.fetchall()
        claims = [dict(zip(['id', 'title', 'status', 'created_at', 'manager_remarks'], row)) for row in rows]
        
        for claim in claims:
            cursor.execute("""
                SELECT transaction_id, amount, category, document_path, description, status, date, rejection_remarks
                FROM hrms.expense_transactions 
                WHERE expense_id = ?
            """, (claim['id'],))
            txs = cursor.fetchall()
            claim['expenses'] = [dict(zip(['transaction_id', 'amount', 'category', 'document_path', 'vendor_name', 'status', 'expense_date', 'rejection_remarks'], t)) for t in txs]
            for exp in claim['expenses']:
                if exp['document_path']:
                    exp['receipt_url'] = f"{request.host_url}api/expenses/view/{exp['document_path']}"
                if exp['expense_date']:
                    if hasattr(exp['expense_date'], 'strftime'):
                        exp['expense_date'] = exp['expense_date'].strftime('%Y-%m-%d')
                    else:
                        exp['expense_date'] = str(exp['expense_date']).split('T')[0]
            claim['total_amount'] = sum(float(t['amount'] or 0) for t in claim['expenses'])
            
        return jsonify({'success': True, 'claims': claims})

    @staticmethod
    def get_group_details(group_id):
        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("""
                SELECT id, title, status, manager_remarks, finance_remarks, emp_id, created_at
                FROM hrms.expense_groups 
                WHERE id = ?
            """, (group_id,))
            row = cursor.fetchone()
            if not row:
                return jsonify({'success': False, 'error': 'Group not found'}), 404
            
            group = dict(zip(['id', 'title', 'status', 'manager_remarks', 'finance_remarks', 'emp_id', 'created_at'], row))
            
            cursor.execute("""
                SELECT transaction_id, amount, category, document_path, description, status, date, rejection_remarks
                FROM hrms.expense_transactions 
                WHERE expense_id = ?
            """, (group_id,))
            txs = cursor.fetchall()
            group['expenses'] = [dict(zip(['transaction_id', 'amount', 'category', 'document_path', 'vendor_name', 'status', 'expense_date', 'rejection_remarks'], t)) for t in txs]
            
            # Add URLs for docs and format dates
            for exp in group['expenses']:
                if exp['document_path']:
                    exp['receipt_url'] = f"{request.host_url}api/expenses/view/{exp['document_path']}"
                if exp['expense_date']:
                    if hasattr(exp['expense_date'], 'strftime'):
                        exp['expense_date'] = exp['expense_date'].strftime('%Y-%m-%d')
                    else:
                        exp['expense_date'] = str(exp['expense_date']).split('T')[0]
            
            return jsonify({'success': True, 'group': group})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def update_draft(tx_id):
        emp_no = session.get('emp_no')
        data = request.json
        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("""
                UPDATE hrms.expense_transactions 
                SET amount = ?, category = ?, description = ?, date = ?
                WHERE transaction_id = ? AND emp_id = ? AND status IN ('DRAFT', 'GROUPED', 'REJECTED')
            """, (data.get('amount', 0), data.get('category'), data.get('vendor'), data.get('date'), tx_id, emp_no))
            conn.commit()
            return jsonify({'success': True, 'message': 'Draft updated'})
        except Exception as e:
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def delete_draft(tx_id):
        emp_no = session.get('emp_no')
        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("DELETE FROM hrms.expense_transactions WHERE transaction_id = ? AND emp_id = ? AND status IN ('DRAFT', 'GROUPED', 'REJECTED')", (tx_id, emp_no))
            conn.commit()
            return jsonify({'success': True, 'message': 'Draft deleted'})
        except Exception as e:
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod

    @staticmethod
    def create_batch():
        data = request.json
        emp_no = session.get('emp_no')
        tx_ids = data.get('transaction_ids', [])
        batch_name = data.get('batch_name', f"Claim - {datetime.now().strftime('%Y-%m-%d')}")
        
        if not tx_ids:
            return jsonify({'success': False, 'error': 'No transactions selected'}), 400
            
        conn = get_connection()
        cursor = conn.cursor()
        try:
            # We start in DRAFT state per user flow
            cursor.execute("""
                INSERT INTO hrms.expense_groups (emp_id, title, status, created_at)
                OUTPUT Inserted.id
                VALUES (?, ?, 'DRAFT', GETDATE())
            """, (emp_no, batch_name))
            group_id = int(cursor.fetchone()[0])
            
            placeholders = ', '.join(['?' for _ in tx_ids])
            cursor.execute(f"UPDATE hrms.expense_transactions SET expense_id = ?, status = 'GROUPED' WHERE transaction_id IN ({placeholders}) AND emp_id = ?", (group_id, *tx_ids, emp_no))
            
            _log_audit(cursor, group_id, emp_no, 'CREATE_DRAFT', 'NONE', 'DRAFT', 'Batch created as draft')
            
            conn.commit()
            return jsonify({'success': True, 'group_id': group_id, 'message': 'Batch created as draft'})
        except Exception as e:
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def submit_batch(group_id):
        emp_no = session.get('emp_no')
        if not emp_no:
            return jsonify({'success': False, 'error': 'Session expired. Please login again.'}), 401
            
        conn = get_connection()
        cursor = conn.cursor()
        try:
            # 1. Get current status to log correctly
            cursor.execute("SELECT status FROM hrms.expense_groups WHERE id = ? AND emp_id = ?", (group_id, emp_no))
            row = cursor.fetchone()
            if not row:
                return jsonify({'success': False, 'error': 'Batch not found or unauthorized'}), 404
            
            old_status = row[0]
            
            # Determine action for logging
            action = 'RESUBMIT' if old_status == 'REJECTED' else 'SUBMIT'
            
            # --- MANAGER BYPASS LOGIC ---
            # If a manager/admin submits their own expense, skip manager approval and go to Finance
            roles = session.get('roles', [])
            is_manager = any(r.lower() in ['manager', 'team lead', 'director', 'admin'] for r in roles)
            
            if is_manager:
                new_status = 'MANAGER_APPROVED'
                bypass_msg = 'Manager submission: Auto-approved for Finance review'
            else:
                new_status = 'RESUBMITTED' if old_status == 'REJECTED' else 'SUBMITTED'
                bypass_msg = f'Batch {action.lower()}ted for approval'

            # Move to new status
            cursor.execute("""
                UPDATE hrms.expense_groups 
                SET status = ? 
                WHERE id = ? AND emp_id = ?
            """, (new_status, group_id, emp_no))
            
            # Also reset all items in the batch to the new status
            cursor.execute("UPDATE hrms.expense_transactions SET status = ? WHERE expense_id = ?", (new_status, group_id))
            
            _log_audit(cursor, group_id, emp_no, action, old_status, new_status, bypass_msg)
            
            # --- NOTIFY MANAGER ---
            cursor.execute("SELECT title FROM hrms.expense_groups WHERE id = ?", (group_id,))
            batch_title = cursor.fetchone()[0]
            manager_id = _get_manager_id(cursor, emp_no)
            if manager_id:
                _create_notification(
                    cursor, 
                    manager_id, 
                    "Expense Claim Submitted", 
                    f"Employee {emp_no} submitted a claim: '{batch_title}'", 
                    'EXPENSE'
                )
            
            conn.commit()
            return jsonify({'success': True, 'message': f'Batch {action.lower()}ted successfully as {new_status}'})
        except Exception as e:
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def update_batch_items(group_id):
        """Add or remove receipts from an existing draft batch."""
        data = request.json
        emp_no = session.get('emp_no')
        add_ids = data.get('add_ids', [])
        remove_ids = data.get('remove_ids', [])
        action_for_removed = data.get('action_for_removed', 'REVOKE') 
        new_title = data.get('title')

        conn = get_connection()
        cursor = conn.cursor()
        try:
            # 0. Update Title if changed
            if new_title:
                cursor.execute("UPDATE hrms.expense_groups SET title = ? WHERE id = ? AND emp_id = ?", (new_title, group_id, emp_no))

            # 1. Add new items
            if add_ids:
                placeholders = ', '.join(['?' for _ in add_ids])
                cursor.execute(f"UPDATE hrms.expense_transactions SET expense_id = ?, status = 'GROUPED' WHERE transaction_id IN ({placeholders}) AND emp_id = ?", (group_id, *add_ids, emp_no))

            # 2. Remove items
            if remove_ids:
                if action_for_removed == 'DELETE':
                    placeholders = ', '.join(['?' for _ in remove_ids])
                    cursor.execute(f"DELETE FROM hrms.expense_transactions WHERE transaction_id IN ({placeholders}) AND emp_id = ?", (*remove_ids, emp_no))
                else: # REVOKE (back to Hub)
                    placeholders = ', '.join(['?' for _ in remove_ids])
                    cursor.execute(f"UPDATE hrms.expense_transactions SET expense_id = NULL, status = 'DRAFT' WHERE transaction_id IN ({placeholders}) AND emp_id = ?", (*remove_ids, emp_no))

            _log_audit(cursor, group_id, emp_no, 'UPDATE_ITEMS', 'DRAFT', 'DRAFT', f'Items updated: +{len(add_ids)}, -{len(remove_ids)}')
            conn.commit()
            return jsonify({'success': True, 'message': 'Batch items updated'})
        except Exception as e:
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def dismantle_batch(group_id):
        emp_no = session.get('emp_no')
        conn = get_connection()
        cursor = conn.cursor()
        try:
            # 1. Return all items to Hub (DRAFT status)
            cursor.execute("""
                UPDATE hrms.expense_transactions 
                SET expense_id = NULL, status = 'DRAFT' 
                WHERE expense_id = ? AND emp_id = ?
            """, (group_id, emp_no))

            # 2. Delete the group
            cursor.execute("DELETE FROM hrms.expense_groups WHERE id = ? AND emp_id = ?", (group_id, emp_no))
            
            _log_audit(cursor, group_id, emp_no, 'DISMANTLE_BATCH', 'DRAFT', 'DELETED', 'Batch dismantled, items returned to Hub')
            
            conn.commit()
            return jsonify({'success': True, 'message': 'Batch dismantled successfully'})
        except Exception as e:
            logger.error(f"Dismantle error: {e}")
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def get_team_submissions():
        emp_no = session.get('emp_no')
        conn = get_connection()
        cursor = conn.cursor()
        
        cursor.execute("SELECT EmpID FROM Employees_hierarchy WHERE ManagerID = ?", (emp_no,))
        team_ids = [row[0] for row in cursor.fetchall()]
        
        if not team_ids:
            return jsonify({'success': True, 'submissions': []})
            
        placeholders = ', '.join(['?' for _ in team_ids])
        cursor.execute(f"""
            SELECT g.id, g.emp_id, eh.EmpName, g.title, g.status, g.created_at,
            COALESCE(g.manager_remarks, (SELECT TOP 1 details FROM hrms.expense_audit_logs WHERE expense_group_id = g.id AND action LIKE 'MANAGER_%' ORDER BY created_at DESC)) as manager_remarks,
            (SELECT COUNT(*) FROM hrms.expense_transactions WHERE expense_id = g.id) as asset_count,
            (SELECT SUM(amount) FROM hrms.expense_transactions WHERE expense_id = g.id) as total_amount
            FROM hrms.expense_groups g
            JOIN Employees_hierarchy eh ON g.emp_id = eh.EmpID
            WHERE g.emp_id IN ({placeholders}) AND g.status != 'DRAFT'
            ORDER BY g.created_at DESC
        """, team_ids)
        
        rows = cursor.fetchall()
        submissions = [dict(zip(['id', 'employee_id', 'employee_name', 'batch_name', 'status', 'created_at', 'manager_remarks', 'asset_count', 'total_amount'], row)) for row in rows]
        
        for sub in submissions:
            sub['total_amount'] = float(sub['total_amount'] or 0)
            
        return jsonify({'success': True, 'submissions': submissions})

    @staticmethod
    def manager_approve(group_id):
        emp_no = session.get('emp_no')
        data = request.json
        action = data.get('action') # APPROVE or REJECT
        remarks = data.get('remarks', 'Processed by Manager')
        rejected_receipt_ids = data.get('rejected_receipt_ids', []) # Legacy support
        individual_rejections = data.get('rejections', {}) # {id: reason}
        
        conn = get_connection()
        cursor = conn.cursor()
        try:
            if action == 'REJECT':
                # Reject entire group
                cursor.execute("UPDATE hrms.expense_groups SET status = 'REJECTED', manager_remarks = ? WHERE id = ?", (remarks, group_id))
                cursor.execute("UPDATE hrms.expense_transactions SET status = 'REJECTED', rejection_remarks = ? WHERE expense_id = ?", (remarks, group_id))
                _log_audit(cursor, group_id, emp_no, 'MANAGER_REJECT_ALL', 'SUBMITTED', 'REJECTED', remarks)
            else:
                # Approve logic (could be partial)
                if individual_rejections:
                    for tid, reason in individual_rejections.items():
                        # Keep it in the batch but mark as REJECTED
                        cursor.execute("UPDATE hrms.expense_transactions SET status = 'REJECTED', rejection_remarks = ? WHERE transaction_id = ?", (reason, tid))
                
                # Mark group as Manager Approved
                # If everything was rejected individually, maybe status should be REJECTED? 
                # For now, stay as MANAGER_APPROVED (partial)
                cursor.execute("UPDATE hrms.expense_groups SET status = 'MANAGER_APPROVED', manager_remarks = ? WHERE id = ?", (remarks, group_id))
                _log_audit(cursor, group_id, emp_no, 'MANAGER_APPROVE', 'SUBMITTED', 'MANAGER_APPROVED', remarks)

            # --- NOTIFY EMPLOYEE ---
            cursor.execute("SELECT emp_id, title FROM hrms.expense_groups WHERE id = ?", (group_id,))
            eg_row = cursor.fetchone()
            if eg_row:
                target_emp, batch_title = eg_row
                notif_title = "Claim Approved" if action != 'REJECT' else "Claim Returned"
                notif_msg = f"Your claim '{batch_title}' was approved by your manager." if action != 'REJECT' \
                           else f"Your claim '{batch_title}' was returned. Reason: {remarks}"
                _create_notification(cursor, target_emp, notif_title, notif_msg, 'EXPENSE')
            
            conn.commit()
            return jsonify({'success': True, 'message': 'Manager review completed'})
        except Exception as e:
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def finance_approve(group_id):
        emp_no = session.get('emp_no')
        data = request.json
        action = data.get('action', 'APPROVE') # APPROVE or REJECT
        remarks = data.get('remarks', 'Final Review by Finance')
        
        conn = get_connection()
        cursor = conn.cursor()
        try:
            new_status = 'FINANCE_APPROVED' if action == 'APPROVE' else 'REJECTED'
            cursor.execute("UPDATE hrms.expense_groups SET status = ?, finance_remarks = ? WHERE id = ?", (new_status, remarks, group_id))
            _log_audit(cursor, group_id, emp_no, 'FINANCE_REVIEW', 'MANAGER_APPROVED', new_status, remarks)
            
            # --- NOTIFY EMPLOYEE ---
            if action == 'APPROVE':
                cursor.execute("SELECT emp_id, title FROM hrms.expense_groups WHERE id = ?", (group_id,))
                eg_row = cursor.fetchone()
                if eg_row:
                    target_emp, batch_title = eg_row
                    _create_notification(
                        cursor, 
                        target_emp, 
                        "Finance Approved", 
                        f"Your claim '{batch_title}' is finance approved and queued for reimbursement.", 
                        'EXPENSE'
                    )

            conn.commit()
            return jsonify({'success': True, 'message': f'Finance action ({action}) successful'})
        except Exception as e:
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def reimburse(group_id):
        emp_no = session.get('emp_no')
        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("UPDATE hrms.expense_groups SET status = 'REIMBURSED' WHERE id = ?", (group_id,))
            _log_audit(cursor, group_id, emp_no, 'REIMBURSEMENT', 'FINANCE_APPROVED', 'REIMBURSED', 'Payment processed')
            
            # --- NOTIFY EMPLOYEE ---
            cursor.execute("SELECT emp_id, title FROM hrms.expense_groups WHERE id = ?", (group_id,))
            eg_row = cursor.fetchone()
            if eg_row:
                target_emp, batch_title = eg_row
                _create_notification(
                    cursor, 
                    target_emp, 
                    "Reimbursed!", 
                    f"Your claim '{batch_title}' has been reimbursed.", 
                    'EXPENSE'
                )

            conn.commit()
            return jsonify({'success': True, 'message': 'Marked as Reimbursed'})
        except Exception as e:
            conn.rollback()
            return jsonify({'success': False, 'error': str(e)}), 500

    @staticmethod
    def get_finance_stats():
        conn = get_connection()
        cursor = conn.cursor()
        try:
            # 1. Pipeline Summary
            cursor.execute("""
                SELECT status, COUNT(*) as count, SUM(total_val) as total
                FROM (
                    SELECT g.status, (SELECT SUM(amount) FROM hrms.expense_transactions WHERE expense_id = g.id) as total_val
                    FROM hrms.expense_groups g
                ) t
                GROUP BY status
            """)
            stats_rows = cursor.fetchall()
            stats = {row[0]: {'count': row[1], 'total': float(row[2] or 0)} for row in stats_rows}

            # 2. Categorical distribution (for approved/reimbursed)
            cursor.execute("""
                SELECT category, SUM(amount) as total
                FROM hrms.expense_transactions t
                JOIN hrms.expense_groups g ON t.expense_id = g.id
                WHERE g.status IN ('FINANCE_APPROVED', 'REIMBURSED')
                GROUP BY category
            """)
            cat_rows = cursor.fetchall()
            categories = [{'category': row[0], 'total': float(row[1] or 0)} for row in cat_rows]

            # 3. Monthly Trend (last 6 months)
            cursor.execute("""
                SELECT FORMAT(created_at, 'MMM yyyy') as month, SUM(amount) as total, COUNT(DISTINCT expense_id) as claims
                FROM hrms.expense_transactions t
                JOIN hrms.expense_groups g ON t.expense_id = g.id
                WHERE g.status IN ('FINANCE_APPROVED', 'REIMBURSED')
                GROUP BY FORMAT(created_at, 'MMM yyyy'), YEAR(created_at), MONTH(created_at)
                ORDER BY YEAR(created_at) DESC, MONTH(created_at) DESC
            """)
            trend_rows = cursor.fetchmany(6)
            trends = [{'month': row[0], 'total': float(row[1] or 0), 'claims': row[2]} for row in trend_rows]

            return jsonify({
                'success': True,
                'stats': stats,
                'categories': categories,
                'trends': trends
            })
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
    @staticmethod
    def update_receipt(transaction_id):
        emp_no = session.get('emp_no')
        if not emp_no:
            return jsonify({'success': False, 'error': 'Session required'}), 401
            
        if 'file' not in request.files:
            return jsonify({'success': False, 'error': 'No file part'}), 400
        
        file = request.files['file']
        if file.filename == '':
            return jsonify({'success': False, 'error': 'No selected file'}), 400
            
        # Imports needed inside method for safety/scope
        import uuid
        from werkzeug.utils import secure_filename
        from azure.storage.blob import BlobServiceClient
        import os
        from db_connection import get_connection
        from utils.azure_ocr import analyze_invoice

        AZURE_STORAGE_CONNECTION_STRING = os.getenv('AZURE_STORAGE_CONNECTION_STRING')
        AZURE_CONTAINER_NAME = os.getenv('AZURE_STORAGE_CONTAINER_NAME', 'employee-details')

        file_content = file.read()
        extracted_data = analyze_invoice(file_content) or {}
        
        amount = extracted_data.get('amount', 0.0)
        vendor = extracted_data.get('vendor', 'Unknown')
        date = extracted_data.get('date', datetime.now().strftime('%Y-%m-%d'))
        category = extracted_data.get('category', 'Misc')

        filename = f"{uuid.uuid4()}_{file.filename}"
        blob_path = f"{emp_no}/expenses/drafts/{filename}"
        
        blob_service_client = BlobServiceClient.from_connection_string(AZURE_STORAGE_CONNECTION_STRING)
        blob_client = blob_service_client.get_blob_client(container=AZURE_CONTAINER_NAME, blob=blob_path)
        blob_client.upload_blob(file_content, overwrite=True)
        
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE hrms.expense_transactions 
            SET document_path = ?, amount = ?, description = ?, date = ?, category = ? 
            WHERE transaction_id = ? AND emp_id = ?
        """, (blob_path, amount, vendor, date, category, transaction_id, emp_no))
        conn.commit()
        
        return jsonify({
            'success': True, 
            'new_url': f"{request.host_url}api/expenses/view/{blob_path}",
            'extracted_data': {
                'amount': amount,
                'vendor': vendor,
                'date': date,
                'category': category
            }
        })

    @staticmethod
    def get_finance_claims():
        status  = request.args.get('status', '').strip()
        search  = request.args.get('search', '').strip()
        from_dt = request.args.get('from_date', '').strip()
        to_dt   = request.args.get('to_date', '').strip()
        submitter_role = request.args.get('submitter_role', '').strip()
        page    = int(request.args.get('page', 1))
        per_page = 20
        offset   = (page - 1) * per_page

        conn = None
        cursor = None
        try:
            conn = get_connection()
            cursor = conn.cursor()

            query = """
                SELECT g.id, g.emp_id, eh.EmpName, g.title,
                       (SELECT SUM(amount) FROM hrms.expense_transactions WHERE expense_id = g.id) AS total_amount,
                       (SELECT COUNT(*) FROM hrms.expense_transactions WHERE expense_id = g.id) AS receipt_count,
                       g.status, g.created_at, g.manager_remarks, g.finance_remarks, eh.ManagerName
                FROM hrms.expense_groups g
                JOIN dbo.Employees_hierarchy eh ON CAST(g.emp_id AS NVARCHAR(20)) = eh.EmpID
                WHERE (eh.EmpName LIKE ? OR g.title LIKE ?)
            """
            params = [f'%{search}%', f'%{search}%']

            if status:
                query += " AND g.status = ?"
                params.append(status)
            
            if submitter_role:
                query += """ 
                    AND EXISTS (
                        SELECT 1 FROM Employee_Role_Map erm
                        JOIN Roles r ON erm.Role_ID = r.Role_id
                        WHERE CAST(erm.EmpID AS NVARCHAR(20)) = CAST(g.emp_id AS NVARCHAR(20))
                        AND r.Role_Name = ?
                    )
                """
                params.append(submitter_role)
            if from_dt:
                query += " AND g.created_at >= ?"
                params.append(from_dt)
            if to_dt:
                query += " AND g.created_at <= ?"
                params.append(to_dt + ' 23:59:59')

            count_q = f"SELECT COUNT(*) FROM ({query}) AS sub"
            cursor.execute(count_q, params)
            total = cursor.fetchone()[0]

            query += " ORDER BY g.created_at DESC OFFSET ? ROWS FETCH NEXT ? ROWS ONLY"
            params.extend([offset, per_page])

            cursor.execute(query, params)
            rows = cursor.fetchall()

            claims = []
            for row in rows:
                claims.append({
                    'id': row[0], 'emp_id': row[1], 'employee_name': row[2],
                    'title': row[3],
                    'total_amount': float(row[4]) if row[4] else 0,
                    'receipt_count': row[5], 'status': row[6],
                    'created_at': row[7].isoformat() if row[7] else None,
                    'manager_remarks': row[8], 'finance_remarks': row[9],
                    'manager_name': row[10]
                })

            return jsonify({'success': True, 'claims': claims, 'total': total, 'page': page})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
        finally:
            if cursor: cursor.close()
            if conn: conn.close()

    @staticmethod
    def get_finance_analytics():
        conn = None
        cursor = None
        try:
            conn = get_connection()
            cursor = conn.cursor()

            # Top 10 employees by approved spend
            cursor.execute("""
                SELECT TOP 10
                    eh.EmpName,
                    COUNT(DISTINCT g.id) AS claim_count,
                    ISNULL(SUM(t.amount), 0) AS total_amount,
                    ISNULL(AVG(t.amount), 0) AS avg_amount
                FROM hrms.expense_groups g
                JOIN dbo.Employees_hierarchy eh
                    ON CAST(g.emp_id AS NVARCHAR(20)) = eh.EmpID
                LEFT JOIN hrms.expense_transactions t ON t.expense_id = g.id
                WHERE g.status IN ('FINANCE_APPROVED', 'REIMBURSED')
                GROUP BY g.emp_id, eh.EmpName
                ORDER BY total_amount DESC
            """)
            top_rows = cursor.fetchall()
            top_employees = [
                {
                    'name': r[0], 'claim_count': r[1],
                    'total_amount': float(r[2] or 0),
                    'avg_amount': float(r[3] or 0)
                }
                for r in top_rows
            ]

            # Breakdown by manager team
            cursor.execute("""
                SELECT
                    eh.ManagerName,
                    COUNT(DISTINCT g.emp_id) AS team_members,
                    COUNT(DISTINCT g.id) AS claim_count,
                    ISNULL(SUM(t.amount), 0) AS total_amount
                FROM hrms.expense_groups g
                JOIN dbo.Employees_hierarchy eh
                    ON CAST(g.emp_id AS NVARCHAR(20)) = eh.EmpID
                LEFT JOIN hrms.expense_transactions t ON t.expense_id = g.id
                WHERE g.status IN ('FINANCE_APPROVED', 'REIMBURSED')
                  AND eh.ManagerName IS NOT NULL
                GROUP BY eh.ManagerName
                ORDER BY total_amount DESC
            """)
            mgr_rows = cursor.fetchall()
            by_manager = [
                {
                    'manager': r[0], 'team_members': r[1],
                    'claim_count': r[2], 'total_amount': float(r[3] or 0)
                }
                for r in mgr_rows
            ]

            # Overall summary numbers
            cursor.execute("""
                SELECT
                    COUNT(CASE WHEN g.status != 'DRAFT' THEN 1 END) AS total_submitted,
                    ISNULL(SUM(CASE WHEN g.status IN ('FINANCE_APPROVED','REIMBURSED')
                        THEN t.total ELSE 0 END), 0) AS approved_amount,
                    ISNULL(SUM(CASE WHEN g.status = 'REJECTED'
                        THEN t.total ELSE 0 END), 0) AS rejected_amount,
                    COUNT(CASE WHEN g.status IN ('FINANCE_APPROVED','REIMBURSED') THEN 1 END) AS approved_count
                FROM hrms.expense_groups g
                OUTER APPLY (
                    SELECT SUM(amount) AS total
                    FROM hrms.expense_transactions WHERE expense_id = g.id
                ) t
            """)
            summary_row = cursor.fetchone()
            total_submitted  = summary_row[0] or 0
            approved_amount  = float(summary_row[1] or 0)
            rejected_amount  = float(summary_row[2] or 0)
            approved_count   = summary_row[3] or 0
            approval_rate    = round((approved_count / total_submitted * 100), 1) if total_submitted else 0
            avg_claim        = round(approved_amount / approved_count, 2) if approved_count else 0

            return jsonify({
                'success': True,
                'summary': {
                    'total_submitted': total_submitted,
                    'approved_amount': approved_amount,
                    'rejected_amount': rejected_amount,
                    'approved_count': approved_count,
                    'approval_rate': approval_rate,
                    'avg_claim': avg_claim
                },
                'top_employees': top_employees,
                'by_manager': by_manager
            })
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
        finally:
            if cursor: cursor.close()
            if conn: conn.close()

    @staticmethod
    def export_csv():
        status  = request.args.get('status', '').strip()
        search  = request.args.get('search', '').strip()
        from_dt = request.args.get('from_date', '').strip()
        to_dt   = request.args.get('to_date', '').strip()

        try:
            conn = get_connection()
            cursor = conn.cursor()

            query = """
                SELECT g.id, eh.EmpName, eh.ManagerName, g.title,
                       (SELECT SUM(amount) FROM hrms.expense_transactions WHERE expense_id = g.id) AS total_amount,
                       (SELECT COUNT(*) FROM hrms.expense_transactions WHERE expense_id = g.id) AS receipt_count,
                       g.status, g.created_at, g.manager_remarks, g.finance_remarks
                FROM hrms.expense_groups g
                JOIN dbo.Employees_hierarchy eh ON CAST(g.emp_id AS NVARCHAR(20)) = eh.EmpID
                WHERE (eh.EmpName LIKE ? OR g.title LIKE ?)
            """
            params = [f'%{search}%', f'%{search}%']

            if status:
                query += " AND g.status = ?"
                params.append(status)
            if from_dt:
                query += " AND g.created_at >= ?"
                params.append(from_dt)
            if to_dt:
                query += " AND g.created_at <= ?"
                params.append(to_dt + ' 23:59:59')

            query += " ORDER BY g.created_at DESC"
            cursor.execute(query, params)
            rows = cursor.fetchall()

            si = io.StringIO()
            cw = csv.writer(si)
            cw.writerow(['Claim ID', 'Employee Name', 'Manager', 'Batch Title', 'Total Amount (INR)', 'Receipt Count', 'Status', 'Submitted Date', 'Manager Remarks', 'Finance Remarks'])

            for row in rows:
                cw.writerow([
                    row[0], row[1], row[2], row[3],
                    f"{float(row[4] or 0):.2f}",
                    row[5], row[6],
                    row[7].strftime('%Y-%m-%d') if row[7] else '',
                    row[8] or '', row[9] or ''
                ])

            output = si.getvalue()
            return Response(
                output,
                mimetype='text/csv',
                headers={"Content-Disposition": f"attachment; filename=expense_claims_{datetime.now().strftime('%Y-%m-%d')}.csv"}
            )
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
        finally:
            if cursor: cursor.close()
            if conn: conn.close()

    @staticmethod
    def export_pdf():
        status  = request.args.get('status', '').strip()
        search  = request.args.get('search', '').strip()
        from_dt = request.args.get('from_date', '').strip()
        to_dt   = request.args.get('to_date', '').strip()

        try:
            conn = get_connection()
            cursor = conn.cursor()

            # Data fetch (same as CSV)
            query = """
                SELECT g.id, eh.EmpName, eh.ManagerName, g.title,
                       (SELECT SUM(amount) FROM hrms.expense_transactions WHERE expense_id = g.id) AS total_amount,
                       (SELECT COUNT(*) FROM hrms.expense_transactions WHERE expense_id = g.id) AS receipt_count,
                       g.status, g.created_at, g.manager_remarks, g.finance_remarks
                FROM hrms.expense_groups g
                JOIN dbo.Employees_hierarchy eh ON CAST(g.emp_id AS NVARCHAR(20)) = eh.EmpID
                WHERE (eh.EmpName LIKE ? OR g.title LIKE ?)
            """
            params = [f'%{search}%', f'%{search}%']
            if status:
                query += " AND g.status = ?"
                params.append(status)
            if from_dt:
                query += " AND g.created_at >= ?"
                params.append(from_dt)
            if to_dt:
                query += " AND g.created_at <= ?"
                params.append(to_dt + ' 23:59:59')

            query += " ORDER BY g.created_at DESC"
            cursor.execute(query, params)
            rows = cursor.fetchall()

            # Stats fetch
            cursor.execute("""
                SELECT 
                    COUNT(*) AS total_count,
                    ISNULL(SUM(t.total), 0) AS total_amount,
                    ISNULL(SUM(CASE WHEN g.status IN ('FINANCE_APPROVED','REIMBURSED') THEN t.total ELSE 0 END), 0) AS approved_amount,
                    COUNT(CASE WHEN g.status = 'MANAGER_APPROVED' THEN 1 END) AS pending_count
                FROM hrms.expense_groups g
                OUTER APPLY (
                    SELECT SUM(amount) AS total
                    FROM hrms.expense_transactions WHERE expense_id = g.id
                ) t
            """)
            stats_row = cursor.fetchone()
            stats = {
                'total_count': stats_row[0] or 0,
                'total_amount': float(stats_row[1] or 0),
                'approved_amount': float(stats_row[2] or 0),
                'pending_count': stats_row[3] or 0
            }

            buffer = io.BytesIO()
            doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30)
            elements = []
            styles = getSampleStyleSheet()

            # Header
            title_style = ParagraphStyle('TitleStyle', parent=styles['Heading1'], alignment=1, spaceAfter=20)
            elements.append(Paragraph("DataSturdy — Expense Report", title_style))
            
            period_str = f"Period: {from_dt if from_dt else 'All Time'} to {to_dt if to_dt else 'Present'}"
            elements.append(Paragraph(period_str, styles['Normal']))
            elements.append(Spacer(1, 0.2 * inch))

            # Stats Table
            stats_header = ['Total Claims', 'Total Amount', 'Approved Amount', 'Pending Finance']
            stats_values = [str(stats['total_count']), f"INR {stats['total_amount']:,.2f}", f"INR {stats['approved_amount']:,.2f}", str(stats['pending_count'])]
            stats_data = [stats_header, stats_values]
            
            stats_table = Table(stats_data, colWidths=[1.3*inch]*4)
            stats_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#2d2d2d")),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('ALIGN', (0,0), (-1,-1), 'CENTER'),
                ('FONTNAME', (0,0), (-1,0), 'Helvetica-Bold'),
                ('BOTTOMPADDING', (0,0), (-1,0), 12),
                ('GRID', (0,0), (-1,-1), 1, colors.black)
            ]))
            elements.append(stats_table)
            elements.append(Spacer(1, 0.4 * inch))

            # Claims Table
            claims_header = ['EmpName', 'Title', 'Amount', 'Status', 'Date']
            table_data = [claims_header]
            for row in rows:
                table_data.append([
                    (row[1][:15] + '..') if row[1] and len(row[1]) > 17 else (row[1] or ''),
                    (row[3][:25] + '..') if row[3] and len(row[3]) > 27 else (row[3] or ''),
                    f"{float(row[4] or 0):,.2f}",
                    row[6] or '',
                    row[7].strftime('%Y-%m-%d') if row[7] else ''
                ])

            # Proportional widths: EmpName=120, Title=160, Amount=70, Status=80, Date=80
            claims_table = Table(table_data, colWidths=[120, 160, 70, 80, 80])
            
            # Styling
            style = TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#2d2d2d")),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 10),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 10),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
                ('ALIGN', (2, 0), (2, -1), 'RIGHT'), # Amount column
            ])
            
            # Alternating row colors
            for i in range(1, len(table_data)):
                if i % 2 == 0:
                    bc = colors.HexColor("#f9f9f9")
                else:
                    bc = colors.white
                style.add('BACKGROUND', (0, i), (-1, i), bc)
            
            claims_table.setStyle(style)
            elements.append(claims_table)

            doc.build(elements)
            pdf_out = buffer.getvalue()
            buffer.close()

            return Response(
                pdf_out,
                mimetype='application/pdf',
                headers={"Content-Disposition": f"attachment; filename=expense_report_{datetime.now().strftime('%Y-%m-%d')}.pdf"}
            )

        except Exception as e:
            logger.error(f"PDF Export Error: {e}")
            return jsonify({'success': False, 'error': str(e)}), 500
        finally:
            if cursor: cursor.close()
            if conn: conn.close()
