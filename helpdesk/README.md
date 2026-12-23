# HelpDesk Pro: Customer Ticket / Token Management System

When a customer hits a problem, they raise a ticket with screenshots and get a unique ticket ID (the "token"). The company reviews the ticket, routes it to the right department and employee within an SLA, fixes the problem, and notifies the customer. The customer then confirms the fix and closes the ticket, or reopens it.

Built with **Python (Flask) + SQLite**, server-rendered HTML, and plain CSS/JS. It needs no Node, no build step and no CDN, so it works offline.

---

## 1. Quick start

```bash
cd helpdesk
python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # macOS / Linux
pip install -r requirements.txt
python main.py
```

Open **http://127.0.0.1:5000**

| Portal   | URL                | Demo login                                   |
|----------|--------------------|----------------------------------------------|
| Customer | `/login`           | `customer@demo.com` / `cust123` (or register) |
| Admin    | `/admin/login`     | `admin@helpdesk.com` / `admin123`             |
| Employee | `/employee/login`  | `rahul@helpdesk.com` / `emp123` (also `priya`, `amit`, `sneha`, `karan`, `neha` @helpdesk.com) |

On first run, the app creates `helpdesk.db` with demo users and 9 sample tickets in every stage, so the dashboards have data to show.
- Reset everything: delete `helpdesk.db` and the files in `uploads/`, then run again.
- Start with no sample tickets: set `HELPDESK_NO_DEMO=1` before the first run.

---

## 2. Features

### Customer panel
- **Login / register**
- **Dashboard**: ticket counts, recent tickets, latest updates from the company, quick *track by ticket ID*
- **Raise ticket**: subject, category, priority, description, error message, steps to reproduce, device/browser, plus attachments:
  - **Capture screen** button (the browser's Screen Capture API grabs a screenshot directly)
  - **Paste a screenshot** with `Ctrl+V` (PrtScr / Win+Shift+S / Cmd+Shift+4)
  - Drag & drop or browse (images, PDF, logs, docs, zip, video; max 10 MB each)
- **My tickets**: track existing issues with filters (All / Active / Needs your reply / Resolved / Closed) and search
- **Ticket view**: ticket ID (copy button), status stepper, SLA target time, assigned team, a timeline of company updates, all attachments, replies with more screenshots, **confirm & close with a 1-5 rating**, or **reopen**

### Admin panel
- **Dashboard**: total, unassigned, in-progress, resolved, SLA-breached and escalated counts; SLA compliance %, average resolution time, CSAT; breakdowns by status, department and priority; a priority queue
- **All customer tickets**: filters by status, priority, department and SLA state, an unassigned-only view, and search
- **Review issue & attachments**: full details, screenshot gallery with lightbox, activity timeline
- **Select department → assign employee**: the employee list filters by department and shows each person's current workload. The department is auto-suggested from the ticket category.
- **Monitor SLA, escalation & resolution**: breached / at-risk / escalated lists, compliance per priority, manual escalation, priority change (recalculates the SLA), status override
- **Reply to customer or add internal notes** (internal notes are never shown to customers)
- **Team & departments**: workload per employee and an add-employee form

### Employee panel
- **Dashboard**: new, in-progress, due-soon/breached and resolved-this-week counts, plus an "attention needed" list
- **View assigned tickets**: sorted by urgency and SLA
- **Open ticket & check evidence**: description, error text, steps, screenshots, customer's previous tickets
- **Investigate**: internal notes with log/screenshot attachments
- **Update status**: *Start working* (In Progress), or *On Hold* while waiting for the customer
- **Resolve**: root cause, resolution details and proof-of-fix attachments
- **Notify customer**: an in-app notification, plus email if SMTP is configured

### System
- Ticket IDs like `TKT-2026-00001`
- **SLA by priority**: Critical 4h · High 8h · Medium 24h · Low 72h
- **Auto-escalation**: Level 1 when the SLA is breached; Level 2 after a further full SLA window. Admins and the assignee are notified.
- In-app notification bell for all three roles. Optional email (see below).
- Security: hashed passwords, CSRF tokens on every form, role-based access (customers only see their own tickets, employees only their assigned tickets), safe file names, attachment access checks, 25 MB request limit

### Optional email notifications
Set these environment variables before running:
```
SMTP_HOST=smtp.gmail.com  SMTP_PORT=587  SMTP_USER=you@gmail.com  SMTP_PASS=<app-password>  SMTP_FROM=you@gmail.com
```
Without them, emails are printed to the console.

---

## 3. Ticket workflow

```
 CUSTOMER                     ADMIN / SUPPORT MANAGER              EMPLOYEE / ENGINEER
 ────────                     ───────────────────────              ───────────────────
 Faces a problem
   │
 Raise ticket + screenshot ─► Ticket created (Open)
   │  gets TKT-ID               SLA clock starts
   │                            │
   │                          Review issue & evidence
   │                          Select department + employee ─────► Notified (Assigned)
   │ ◄── "assigned to X team"                                       │
   │                                                              Open ticket, check evidence
   │ ◄── "engineer working on it" ───────────────────────────────  Start working (In Progress)
   │                                                              Investigate (internal notes)
   │ ◄── "please share details" (On Hold) ───────────────────────  Need info? Ask customer
   │ Reply + more screenshots ───────────────────────────────────►  Resumes
   │                          Monitors SLA ──► auto-escalate L1/L2  Fix the problem
   │ ◄── "resolved: <details>" ──────────────────────────────────  Resolve + root cause + notify
 Confirm & rate (Closed)
   or Reopen (Reopened) ─────────────────────────────────────────►  back to the queue
```

Statuses: `Open → Assigned → In Progress → (On Hold) → Resolved → Closed` (+ `Reopened`)

---

## 4. How large companies run this process

This project copies the **ITIL-style Incident / Case Management** process that large companies run on enterprise platforms:

| Platform | Typical users |
|---|---|
| **ServiceNow** (ITSM / Customer Service Management) | Large enterprises across banking, pharma, IT services and government. It is the most common choice for Fortune 500 / Global 2000 companies. |
| **Salesforce Service Cloud** | B2C and B2B companies running customer-facing case management |
| **Zendesk** | Product and e-commerce companies with high-volume customer support |
| **Jira Service Management** (Atlassian) | Tech and product companies, especially where support escalates bugs to engineering |
| **Freshdesk / Freshservice** (Freshworks) | Mid-size and growing companies |
| **Zoho Desk** | SMBs and mid-market, popular in India |

Indian IT services companies (Infosys, TCS, Wipro, HCLTech, Tech Mahindra and others) run this exact workflow daily for their clients' application and infrastructure support, usually inside the client's ServiceNow or Jira instance, with L1 → L2 → L3 support tiers and contractual SLAs.

**Typical enterprise workflow (ITIL incident management):**
1. **Logging**: the customer or employee raises a ticket through a portal, email, chat or phone, and gets an incident/case number.
2. **Categorisation & prioritisation**: priority = *impact × urgency* (P1-P4), which sets the SLA.
3. **Routing / assignment**: the ticket goes to an assignment group (department) by rules or AI, then to an individual agent.
4. **L1 → L2 → L3 support**: L1 handles known issues and FAQs. Anything harder escalates to L2 specialists or L3 engineering/vendor.
5. **Investigation & diagnosis**: work notes (internal) are kept separate from customer-visible comments.
6. **SLA monitoring**: response and resolution timers, warnings at 50/75%, and automatic escalation to managers on breach.
7. **Resolution**: the fix is applied, the resolution code and root cause are recorded, and the customer is notified.
8. **Closure**: the customer confirms, or the ticket auto-closes after X days. A CSAT survey is sent.
9. **Problem management**: repeated incidents are linked to a *Problem* record for a permanent root-cause fix. Knowledge-base articles are created.

This project implements steps 1-8. Possible extensions: email-to-ticket, knowledge base, auto-close after N days, problem records, a reporting export, and AI auto-categorisation.

---

## 5. Project structure

```
helpdesk/
├── main.py                 # entire backend: DB schema, auth, SLA engine, all routes
├── requirements.txt
├── README.md
├── helpdesk.db             # created on first run
├── uploads/                # ticket attachments (created on first run)
├── static/
│   ├── css/style.css       # minimal monochrome theme, one accent colour
│   └── js/app.js           # screen capture, paste, drag-drop, tabs, lightbox
└── templates/
    ├── base.html, macros.html, index.html, login.html, register.html,
    ├── notifications.html, error.html
    ├── customer/  dashboard · new_ticket · tickets · ticket
    ├── admin/     dashboard · tickets · ticket · sla · team
    └── employee/  dashboard · tickets · ticket
```

### Database tables
`departments` · `users` (role = customer | admin | employee) · `tickets` · `ticket_updates` (timeline; `is_internal` flag) · `attachments` · `notifications`

### Main routes
| Area | Routes |
|---|---|
| Customer | `/customer/dashboard`, `/customer/tickets/new`, `/customer/tickets`, `/customer/tickets/<TKT-ID>`, `/customer/track?ticket_no=` |
| Admin | `/admin/dashboard`, `/admin/tickets`, `/admin/tickets/<id>`, `/admin/sla`, `/admin/team` |
| Employee | `/employee/dashboard`, `/employee/tickets`, `/employee/tickets/<id>` |
| Shared | `/notifications`, `/attachment/<id>`, `/logout` |

> **Note on "Capture screen":** browsers only allow screen capture on `localhost` or HTTPS sites. If you deploy to a server, put it behind HTTPS. Paste and upload work everywhere.

### Before production
Set `HELPDESK_SECRET` to a long random string, change the demo passwords, run behind a WSGI server (`pip install waitress` → `waitress-serve --port=5000 main:app`), and serve over HTTPS.
