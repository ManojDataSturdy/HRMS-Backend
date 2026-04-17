"""
Adaptive Cards Generator for Outlook Actionable Messages
Generates JSON for Leave Approval Request and Card Updates.
"""

import json
import os

# Base URL for the backend API (must be publicly accessible for Outlook Actionable Messages)
# For localhost development, use a tunneling service (e.g., ngrok) URL here.
API_BASE_URL = os.getenv('ACTIONABLE_MESSAGE_API_BASE_URL', 'http://localhost:5000')

def get_leave_request_card(emp_name, emp_no, leave_type, date_from, date_to, reason, app_id, token):
    """
    Generates the Adaptive Card JSON for a Leave Request.
    Target URL: /api/leave-action
    """
    
    # Action URL
    action_url = f"{API_BASE_URL}/api/leave-action"
    
    card = {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.0",
        "originator": os.getenv('ACTIONABLE_MESSAGE_PROVIDER_ID', ''), # Optional: Provider ID from Outlook Dev Dashboard
        "theme": "ElectricBlue", 
        "body": [
            {
                "type": "Container",
                "style": "emphasis",
                "items": [
                    {
                        "type": "TextBlock",
                        "text": "Leave Approval Required",
                        "weight": "Bolder",
                        "size": "Medium",
                        "color": "Accent"
                    },
                    {
                        "type": "TextBlock",
                        "text": f"{emp_name} ({emp_no})",
                        "isSubtle": True,
                        "spacing": "None"
                    }
                ]
            },
            {
                "type": "Container",
                "items": [
                    {
                        "type": "FactSet",
                        "facts": [
                            {"title": "Leave Type:", "value": leave_type},
                            {"title": "From:", "value": date_from},
                            {"title": "To:", "value": date_to},
                            {"title": "Reason:", "value": reason}
                        ]
                    }
                ]
            },
            {
                "type": "TextBlock",
                "text": "Please approve or reject this request below. This action will update the leave status directly.",
                "wrap": True,
                "size": "Small",
                "isSubtle": True
            }
        ],
        "actions": [
            {
                "type": "Action.Http",
                "title": "Approve",
                "style": "positive",
                "method": "POST",
                "url": action_url,
                "body": json.dumps({
                    "action": "approve",
                    "app_id": app_id,
                    "token": token,
                    "manager_comment": "{{comment.value}}"
                }),
                "headers": [
                    {"name": "Authorization", "value": "Bearer {{token}}"}, # Outlook handles token injection? No, usually bearer is from Microsoft
                    {"name": "Content-Type", "value": "application/json"}
                ]
            },
            {
                "type": "Action.Http",
                "title": "Reject",
                "style": "destructive",
                "method": "POST",
                "url": action_url,
                "body": json.dumps({
                    "action": "reject",
                    "app_id": app_id,
                    "token": token,
                    "manager_comment": "{{comment.value}}"
                }),
                "headers": [
                     {"name": "Content-Type", "value": "application/json"}
                ]
            },
             {
                "type": "Action.ShowCard",
                "title": "Add Comment",
                "card": {
                    "type": "AdaptiveCard",
                    "body": [
                        {
                            "type": "Input.Text",
                            "id": "comment",
                            "isMultiline": True,
                            "placeholder": "Enter comments (optional)"
                        }
                    ],
                    "actions": [
                        {
                            "type": "Action.Http",
                            "title": "Approve with Comment",
                            "method": "POST",
                            "url": action_url,
                            "body": json.dumps({
                                "action": "approve",
                                "app_id": app_id,
                                "token": token,
                                "manager_comment": "{{comment.value}}"
                            })
                        },
                         {
                            "type": "Action.Http",
                            "title": "Reject with Comment",
                            "method": "POST",
                            "url": action_url,
                            "body": json.dumps({
                                "action": "reject",
                                "app_id": app_id,
                                "token": token,
                                "manager_comment": "{{comment.value}}"
                            })
                        }
                    ]
                }
            }
        ]
    }
    
    return json.dumps(card)

def get_card_update(status, message):
    """
    Returns the JSON for the 'Update' card that replaces the original card after action.
    """
    color = "Good" if status == "Approved" else "Attention"
    title_text = f"Leave Request {status}"
    
    card = {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.0",
        "hideOriginalBody": True,
        "body": [
            {
                "type": "Container",
                "style": color.lower(), # 'good' or 'attention' usually maps to style classes
                "items": [
                    {
                        "type": "TextBlock",
                        "text": title_text,
                        "weight": "Bolder",
                        "size": "Medium",
                        "color": color
                    },
                    {
                        "type": "TextBlock",
                        "text": message,
                        "wrap": True
                    }
                ]
            }
        ]
    }
    
    return json.dumps(card)
