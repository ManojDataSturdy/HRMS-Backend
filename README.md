# DataSturdy Assistant  — HRMS Backend

> A enterprise assistant built with **CrewAI**, **Flask**, **Azure OpenAI**, and **Azure SQL Server** to help employees manage leave, timesheets, expenses, employee details, and company policies — all through natural language.

---

## Table of Contents

- [Overview](#overview)
- [Features](#features)
- [Architecture](#architecture)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [Getting Started](#getting-started)
  - [Prerequisites](#prerequisites)
  - [Installation](#installation)
  - [Environment Variables](#environment-variables)
  - [Database Setup](#database-setup)
  - [Running the App](#running-the-app)
- [API Endpoints](#api-endpoints)
- [AI Agents](#ai-agents)
- [Leave Management](#leave-management)
- [Timesheet Management](#timesheet-management)
- [Expense Claims](#expense-claims)
- [Employee Details](#employee-details)
- [Admin & Policy Management](#admin--policy-management)
- [Email Notifications](#email-notifications)

---

## Overview

**DataSturdy  Assistant** is an enterprise-grade conversational AI + backend that routes employee queries to specialized AI agents. An **Intent Classifier Agent** automatically determines which domain the query belongs to and dispatches it to the correct specialist agent.

The system integrates seamlessly with a **Next.js frontend** via a REST + WebSocket (Socket.IO) API.

---

## ✨ Features

- **Multi-Agent Routing** — Intent classifier auto-routes to the right specialist agent
- **Leave Management** — Apply, track, review, approve/reject leave via natural language & UI
- **Timesheet Tracking** — Daily time entries per project with monthly summaries & manager approval
- **Expense Claims** — Submit, review, and approve expense reimbursements with receipt uploads to Azure Blob Storage
- **Employee Details** — Self-service profile management with document uploads (PAN, Aadhar, PF, Passport, academic transcripts)
- **Policy Search** — Semantic search over company handbook using vector embeddings (Supabase RAG)
- **Certification Lookup** — Query employee certification data from Excel
- **Data Analytics & Charts** — Generate visualizations from employee data
- **Email Notifications** — Manager approval/rejection emails via Microsoft Graph API
- **Real-time Notifications** — WebSocket (Socket.IO) push for leave status updates
- **Azure AD Authentication** — Single Sign-On with Azure Active Directory (MSAL)
- **Chat Sessions** — Persistent session management per employee
- **Holiday Calendar** — Company and optional holiday lookups
- **Role-Based Access Control** — Admin, Manager, Finance, Director roles via `Employee_Role_Map`
- **Project Management** — Create/manage projects and employee allocations
- **Admin Panel** — User management, role assignment, team structure, leave & expense policy configuration

---

## 🏛️ Architecture

```
┌─────────────────────────────────────────────────────────┐
│                   Next.js Frontend (Port 3000)           │
└─────────────────────────┬───────────────────────────────┘
                          │ REST + Socket.IO
┌─────────────────────────▼───────────────────────────────┐
│              Flask Backend API (Port 5000)               │
│              ┌─────────────────────────┐                 │
│              │       app_ui.py         │  (core routes)  │
│              └─────────────────────────┘                 │
│              ┌─────────────────────────┐                 │
│              │  employee_details.py    │  (Blueprint)     │
│              └─────────────────────────┘                 │
│              ┌─────────────────────────┐                 │
│              │   expense_claims.py     │  (Blueprint)     │
│              └─────────────────────────┘                 │
└─────────────────────────┬───────────────────────────────┘
                          │
┌─────────────────────────▼───────────────────────────────┐
│           Multi-Agent System (assistant.py)              │
│                                                          │
│  ┌─────────────────┐   Intent Classifier                 │
│  │  Policy Agent   │◄──────────────────────►             │
│  │ (Supabase RAG)  │                                     │
│  └─────────────────┘                                     │
│  ┌──────────────────┐                                    │
│  │ Certificate Agent│  (Excel Data Analysis)             │
│  └──────────────────┘                                    │
│  ┌──────────────────┐                                    │
│  │   Leave Agent    │  (DB + Email Notifications)        │
│  └──────────────────┘                                    │
└──────────────┬──────────────────────────────────────────┘
               │
   ┌───────────┴──────────────────────────────┐
   │                    │                      │
   ▼                    ▼                      ▼
Azure SQL Server    Supabase (pgvector)    Azure OpenAI (GPT-4o)
- Employee_Leave_  - policy_documents      - Chat completions
  Summary            (vector embeddings)   - Vector embeddings
- Leave_Applica-                            - Intent classification
  tions
- chat_history
- chat_sessions
- daily_timesheets
- expense_claims
- employee_details
- Employees_hierarchy
- Roles / Employee_Role_Map
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| **AI Framework** | [CrewAI](https://crewai.com/) |
| **LLM** | Azure OpenAI (GPT-4o) |
| **Vector Search** | Supabase pgvector (RAG for policies) |
| **Backend** | Flask + Flask-SocketIO |
| **Database** | Azure SQL Server via pyodbc |
| **Auth** | Azure Active Directory (MSAL) |
| **Email** | Microsoft Graph API |
| **Blob Storage** | Azure Blob Storage (receipts & documents) |
| **Data** | Pandas, OpenPyXL (certifications from Excel) |
| **Charts** | Matplotlib |
| **Package Manager** | [uv](https://github.com/astral-sh/uv) |
| **Python Version** | 3.12+ |

---

## Project Structure

```
OnePrompt-Backend/
├── app_ui.py                  # Main Flask app — API routes, Socket.IO, auth, admin, project mgmt
├── assistant.py               # CrewAI multi-agent system & all tool definitions
├── db_connection.py           # Database helper functions (Azure SQL Server via pyodbc)
├── employee_details.py        # Employee details Blueprint (CRUD, doc uploads, Azure Blob)
├── expense_claims.py          # Expense claims Blueprint (submit, approve, receipt uploads)
├── timesheet_queries.py       # Timesheet DB query helpers
├── adaptive_cards.py          # Microsoft Teams Adaptive Card generation
├── ingest_handbook.py         # Script to chunk & embed policy docs into Supabase
├── migrate_policy_tables.py   # Migration script for leave_policies & leave_types tables
├── app.py                     # CLI interface (standalone terminal chat)
├── main.py                    # Entry point scaffold
│
├── SQLQuery.sql               # Master SQL Server schema definitions & seed data
├── supabase_tables.sql        # Supabase (PostgreSQL) schema definitions
├── migration_leave_policies.sql  # Leave policies table migration
├── sql_migration_add_leave_columns.sql  # Migration to add missing columns
│
├── Certification.xlsx         # Employee certification data source
├── Employee_Handbook.docx     # Company policy document for RAG ingestion
│
├── pyproject.toml             # Project metadata & dependencies (uv)
├── .env                       # Environment variables (not committed)
├── .gitignore                 # Git ignore rules
└── static/                    # Static files (charts, generated images)
```

---

## Getting Started

### Prerequisites

- Python **3.12+**
- [uv](https://github.com/astral-sh/uv) package manager (`pip install uv`)
- Azure SQL Server database (or local SQL Server with ODBC Driver 17)
- A Supabase project with the tables defined in `supabase_tables.sql` (for policy RAG)
- Azure OpenAI deployment (GPT-4o + embeddings model)
- Azure AD App registration (for SSO)
- Microsoft Graph API app permissions (`Mail.Send`)
- Azure Blob Storage account (for employee documents & expense receipts)

### Installation

```bash
# Clone the repository
git clone https://github.com/DS-ShashankHS/OnePrompt-Backend.git
cd OnePrompt-Backend

# Install dependencies using uv
uv sync
```

### Environment Variables

Create a `.env` file in the project root with the following keys:

```env
# Azure OpenAI
AZURE_OPENAI_ENDPOINT=https://<your-resource>.openai.azure.com/
AZURE_OPENAI_API_KEY=<your-api-key>
AZURE_OPENAI_API_VERSION=2025-01-01-preview
AZURE_OPENAI_DEPLOYMENT=gpt-4o
AZURE_EMBEDDING_DEPLOYMENT=text-embedding-3-small

# Supabase (for policy document vector search)
SUPABASE_URL=https://<your-project>.supabase.co
SUPABASE_KEY=<your-anon-or-service-role-key>

# Azure SQL Server (primary database via pyodbc)
DB_SERVER=<sql-server-host>
DB_USERNAME=<username>
DB_PASSWORD=<password>
DB_NAME=generaldb

# Microsoft Graph API (for approval emails)
GRAPH_CLIENT_ID=<azure-app-client-id>
GRAPH_CLIENT_SECRET=<azure-app-client-secret>
GRAPH_TENANT_ID=<azure-tenant-id>
GRAPH_SENDER_EMAIL=<licensed-mailbox@yourdomain.com>

# Azure Blob Storage (for employee documents & expense receipts)
AZURE_STORAGE_CONNECTION_STRING=<your-azure-storage-connection-string>
AZURE_STORAGE_CONTAINER_NAME=employee-details

# CORS (comma-separated list of allowed origins)
CORS_ORIGINS=http://localhost:3000

# Leave action base URL (for email approval/rejection links)
ACTIONABLE_MESSAGE_API_BASE_URL=http://localhost:5000
```

### Database Setup

1. **Azure SQL Server** — Run the schema definitions in `SQLQuery.sql` to create all core tables:
   - `Employee_Leave_Summary` — Employee leave balances
   - `Leave_Applications` — Leave application records
   - `Leave_Application_Audit` — Audit trail for leave actions
   - `chat_history` — Chat records with session support
   - `chat_sessions` — Session grouping for chats
   - `agent_trail` — Agent reasoning trail per chat
   - `daily_timesheets` — Timesheet entries
   - `projects` — Project definitions
   - `employee_projects` — Employee-project assignments
   - `employee_details` — Employee personal/bank/family details
   - `expense_claims` — Expense reimbursement records
   - `expense_categories` — Expense category configuration
   - `Employees_hierarchy` — Org hierarchy for manager lookups
   - `Roles` / `Employee_Role_Map` — RBAC tables
   - `login_audit` — Login event tracking
   - `holidays` — Holiday calendar
   - `leave_policies` — Configurable leave policy rules
   - `leave_types` — Leave type definitions

2. **Supabase** — Run `supabase_tables.sql` for the `policy_documents` table (vector embeddings for RAG).

3. **Migrations** — Run any pending migrations:
   ```bash
   # Seed leave policy rules
   uv run python migrate_policy_tables.py
   ```

### Running the App

```bash
# Start the Flask backend (port 5000)
uv run python app_ui.py
```

The frontend (Next.js) should be running separately on **port 3000**.

To ingest / re-index the company handbook into Supabase vector store:

```bash
uv run python ingest_handbook.py
```

---

## API Endpoints

### Authentication
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/login` | Azure AD SSO login |
| `POST` | `/api/logout` | Clear session |
| `GET` | `/api/user-info` | Get current user info (name, gender) |
| `GET` | `/api/health` | Health check endpoint |

### Chat & AI
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/ask` | Submit a query to the AI agents |
| `GET` | `/api/history` | Retrieve chat history |
| `DELETE` | `/api/delete-chat/<chat_id>` | Delete a specific chat |
| `POST` | `/api/clear-all` | Clear all chat history |
| `GET` | `/api/agent-trail/<chat_id>` | Get the agent reasoning trail |

### Sessions
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/sessions` | List all sessions for user |
| `POST` | `/api/sessions` | Create a new session |
| `PUT` | `/api/sessions/<id>` | Rename a session |
| `DELETE` | `/api/sessions/<id>` | Delete a session |
| `GET` | `/api/sessions/<id>/chats` | Get chats in a session |

### Leave Management
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/dashboard/<emp_no>` | Full dashboard data (balance, history, upcoming) |
| `GET` | `/api/get-leave-summary/<emp_no>` | Leave balance summary |
| `GET` | `/api/my-leave-history` | Leave application history |
| `GET` | `/api/prefill-leave-form/<emp_no>` | Pre-fill leave form data |
| `POST` | `/api/review-leave-application` | AI-assisted leave review |
| `POST` | `/api/apply-leave` | Submit leave application |
| `GET` | `/api/apply-leave/form-data` | Get form metadata (leave types, balance) |
| `POST` | `/api/apply-leave/submit` | Submit leave via form |
| `GET` | `/api/leave/team-requests` | Manager: view team leave requests |
| `POST` | `/api/leave/manager-action` | Manager: approve/reject leave |
| `GET` | `/api/holidays` | Get holiday calendar |

### Leave Approval (Email Links)
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/leave-action` | Email approval/rejection landing page |
| `POST` | `/api/leave-action/confirm` | Confirm approval/rejection with comments |
| `GET` | `/api/approve-leave/<id>/<token>` | Direct approve link (legacy) |
| `GET` | `/api/decline-leave/<id>/<token>` | Direct decline link (legacy) |

### Notifications
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/notifications` | Get leave status notifications |
| `POST` | `/api/notifications/mark-read` | Mark notifications as read |

### Timesheet
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/timesheet/employee-info` | Get employee timesheet info |
| `GET` | `/api/timesheet/projects` | Get assigned projects |
| `GET` | `/api/timesheet/holidays` | Get holidays for timesheet blocking |
| `GET` | `/api/timesheet/monthly` | Get monthly timesheet summary |
| `GET` | `/api/timesheet/day` | Get daily timesheet entries |
| `POST` | `/api/timesheet/submit` | Submit timesheet entries |
| `GET` | `/api/timesheet/summary` | Get timesheet summary stats |
| `GET` | `/api/timesheet/summary/detail` | Get detailed timesheet breakdown |
| `GET` | `/api/timesheet/team` | Manager: viewable team members |
| `GET` | `/api/timesheet/manager/summary` | Manager: team timesheet overview |
| `POST` | `/api/timesheet/manager/approve` | Manager: approve timesheets |

### Employee Details (Blueprint)
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/employee-details` | Get own details (or team member via `?view_emp_id=`) |
| `POST` | `/api/employee-details` | Save / update employee details |
| `GET` | `/api/employee-details/team` | Get viewable team list |
| `GET` | `/api/employee-summary` | Generate comprehensive summary |
| `POST` | `/api/upload-document` | Upload document to Azure Blob |
| `POST` | `/api/get-document` | Securely retrieve a document |
| `POST` | `/api/delete-document` | Delete a document from Blob |

### Expense Claims (Blueprint)
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/expenses/config` | Get categories, limits, remaining balance |
| `POST` | `/api/expenses/upload-receipt` | Upload receipt to Azure Blob |
| `POST` | `/api/expenses/submit` | Submit expense claim(s) |
| `GET` | `/api/expenses/my-claims` | Get own expense claims |
| `GET` | `/api/expenses/team-claims` | Manager: view team claims |
| `GET` | `/api/expenses/all-claims` | Admin: view all claims |
| `GET` | `/api/expenses/categories` | Get expense categories |
| `POST` | `/api/expenses/categories` | Admin: create category |

### Admin & Project Management
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/admin/users` | List all users |
| `GET` | `/api/admin/roles` | List available roles |
| `POST` | `/api/admin/set-roles` | Assign roles to users |
| `POST` | `/api/admin/add-employee` | Add new employee |
| `DELETE` | `/api/admin/employee/<id>` | Remove employee |
| `GET` | `/api/admin/teams` | Get team structure |
| `POST` | `/api/admin/teams/add-member` | Add team member |
| `POST` | `/api/admin/teams/remove-member` | Remove team member |
| `GET` | `/api/project-mgmt/projects` | List projects |
| `POST` | `/api/project-mgmt/projects` | Create project |
| `PUT` | `/api/project-mgmt/projects/<id>` | Update project |
| `DELETE` | `/api/project-mgmt/projects/<id>` | Delete project |
| `GET` | `/api/project-mgmt/employees` | List employees for allocation |
| `GET` | `/api/project-mgmt/allocations/<code>` | Get project allocations |
| `POST` | `/api/project-mgmt/allocations` | Allocate employee to project |
| `POST` | `/api/project-mgmt/allocations/remove` | Remove allocation |
| `POST` | `/api/project-mgmt/allocations/details` | Get allocation details |

### Policy Configuration (Admin)
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/policy/expense-categories` | List expense categories |
| `POST` | `/api/policy/expense-categories` | Create expense category |
| `PUT` | `/api/policy/expense-categories/<id>` | Update expense category |
| `DELETE` | `/api/policy/expense-categories/<id>` | Delete expense category |
| `GET` | `/api/policy/leave-types` | List leave types |
| `POST` | `/api/policy/leave-types` | Create leave type |
| `PUT` | `/api/policy/leave-types/<id>` | Update leave type |
| `DELETE` | `/api/policy/leave-types/<id>` | Delete leave type |
| `GET` | `/api/policy/leave` | List leave policy rules |
| `POST` | `/api/policy/leave` | Create leave policy rule |
| `PUT` | `/api/policy/leave/<id>` | Update leave policy rule |
| `DELETE` | `/api/policy/leave/<id>` | Delete leave policy rule |

### WebSocket Events (Socket.IO)
| Event | Direction | Description |
|---|---|---|
| `join` | Client → Server | Join personal notification room |
| `joined` | Server → Client | Confirmation of room join |
| `leave_notification` | Server → Client | Real-time leave status push |

---

## AI Agents

The system uses **CrewAI** to orchestrate a team of specialized agents:

| Agent | Domain | Key Tools |
|---|---|---|
| **Intent Classifier** | Routing | Classifies query → policy / certification / leave |
| **Policy Expert** | Company policies & HR | `document_search_tool` (Supabase RAG) |
| **Certification Specialist** | Employee certifications | `get_employee_certificate_info` (Excel) |
| **Leave Management Agent** | Leave & holidays | `get_employee_leave_balance`, `apply_leave`, `get_holidays_list`, `get_employee_leave_transactions`, `resolve_relative_date` |

---

## Leave Management

Employees can interact with the leave system in natural language:

- `"What is my leave balance?"` → Shows remaining CL, SL, EL, OH, ML, PL
- `"Apply SL tomorrow"` → Opens pre-filled leave form
- `"Show my pending leave applications"` → Lists all pending requests
- `"Cancel my leave on 5th March"` → Cancels an approved or pending leave
- `"List all company holidays"` → Shows the holiday calendar

### Supported Leave Types

| Code | Name | Default Annual Allocation |
|---|---|---|
| CL | Casual Leave | 12 days |
| SL | Sick Leave | 12 days |
| EL | Earned Leave | 20 days |
| OH | Optional Holiday | 2 days |
| ML | Maternity Leave | 180 days (Female only) |
| PL | Paternity Leave | 10 days (Male only) |

### Leave Policy Rules

The `leave_policies` table stores configurable rules:
- **CL** — Max 2 continuous working days
- **SL** — Max 1 day retroactive application
- **EL** — 7 days minimum advance notice
- **ML** — Female employees only
- **PL** — Male employees only
- **OH** — Max 2 per year

---

## Timesheet Management

- **Daily Entries** — Log hours per project per day
- **Monthly Calendar View** — See logged days at a glance
- **Manager Approval** — Managers can review and approve team timesheets
- **Weekly/Monthly Summaries** — Aggregated hours and submission stats

---

## Expense Claims

- **Submit Claims** — Employees submit expense claims with receipt uploads (PDF, JPG, PNG ≤ 250 KB)
- **Category-Based Limits** — Quarterly spending limits per expense category (Indian Financial Year quarters)
- **Dynamic Limits** — Some categories (e.g., Awards) have limits based on family size
- **Multi-Level Approval** — Manager → Finance approval workflow
- **Azure Blob Storage** — Receipts stored in structured paths: `{emp_no}/expense/expense_Q{q}_{fy}/{category}_bills/{uuid}.{ext}`
- **Batch Submissions** — Submit multiple expenses in a single request with a batch heading

---

## Employee Details

- **Self-Service Profile** — Employees manage their own personal, contact, bank, and family information
- **Document Uploads** — Upload PAN, Aadhar, PF, Passport, and academic documents to Azure Blob Storage
- **Secure Access** — Documents are served via authenticated POST endpoint (not public URLs)
- **Manager View** — Managers can view (read-only) team member profiles
- **Admin/Director Override** — Full access to all employee details

---

## Admin & Policy Management

- **User Management** — Add/remove employees, assign roles
- **Role-Based Access** — Admin, Manager, Finance, Director roles
- **Team Management** — Build org hierarchy (`Employees_hierarchy`)
- **Project Management** — Create projects, allocate employees
- **Leave Policy Config** — Configure leave types, rules, and allocations
- **Expense Policy Config** — Define expense categories and quarterly limits

---

## Email Notifications

When a leave application is submitted:

1. **Manager** receives an approval request email with **Approve / Reject** action links
2. When the manager clicks a link, they are taken to a **two-step confirmation page** where they can optionally add comments
3. **Employee** receives a final status email with the manager's decision and comments
4. A **real-time WebSocket notification** is pushed to the employee's browser

Email sending is powered by the **Microsoft Graph API** — supports both delegated (user token) and application-level (`Mail.Send`) flows.

---

## License

This project is proprietary and confidential. © 2026 DataSturdy Consulting. All rights reserved.
