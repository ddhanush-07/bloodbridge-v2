# BloodBridge — Emergency Blood Donation Coordination Platform

**Live Demo (HTTPS on AWS):** https://43.204.235.38.sslip.io/  
**Admin Login:** https://43.204.235.38.sslip.io/login

BloodBridge bridges the gap between **blood donors**, **recipients**, and **hospitals** during critical medical emergencies. Built with **Python (Flask)**, **Boto3**, **Amazon DynamoDB**, **Amazon SNS**, **AWS IAM Roles / Instance Profiles**, **Nginx + Let's Encrypt HTTPS**, and **Amazon EC2**.

---

## 1. Project Overview

Many patients face life-threatening delays because hospitals and families struggle to quickly locate compatible, available blood donors. **BloodBridge** provides a unified, responsive command center where donors register their blood group, city, and availability; hospitals monitor blood bank stock and raise urgent requests; compatible donors are ranked automatically using clinical RBC compatibility rules; and real-time alerts are dispatched via **Amazon SNS**.

## 2. Problem Statement

- Hospitals and families lose valuable minutes searching for matching blood donors manually during emergencies.
- Existing informal channels (group chats, calls) lack live availability, cooldown eligibility tracking, or structured status workflows.
- Rare blood groups (such as `O-`, `AB-`, `B-`) require fast compatibility-aware matching across nearby donors and partner blood banks.

## 3. Key Features

- **Command Center Dashboard (`/`)**: Live KPIs (available donors, active/critical requests, fulfilled units, SNS alerts sent), 8-group Blood Availability Matrix, recent emergency requests, SNS alert feed, and interactive RBC compatibility chart.
- **Donor Directory & Emergency Search (`/donors`)**: Full CRUD for donors, search by blood group, city, availability, and **RBC-compatible donor matching** (e.g., `O-` universal donors matched for all recipients), quick availability toggle, cooldown tracking (`90 days` post-donation), and SNS subscription flag.
- **Blood Requests & Status Tracking (`/requests`, `/requests/<id>`)**: Create critical/high/standard blood requests with auto-matching against available compatible donors, interactive status pipeline (`Open` → `Matched` → `Accepted` → `Fulfilled` / `Cancelled`), donor acceptance updates, automatic donor donation count & cooldown updates on fulfillment, and request-level timeline history.
- **Partner Hospitals & Blood Bank Stock (`/hospitals`)**: Full CRUD for hospital profiles, 8-group inventory grid with one-click `−` / `+` stock adjustments, low/critical stock indicators, and pre-filled emergency request launch links.
- **Amazon SNS Notification Center (`/notifications`)**: Full audit log of all notification events (`DONOR_REGISTERED`, `REQUEST_CREATED`, `DONOR_MATCHED`, `DONOR_ALERT`, `REQUEST_ACCEPTED`, `REQUEST_FULFILLED`, `REQUEST_CANCELLED`, `EMERGENCY_BROADCAST`) with live topic ARN display and manual emergency broadcast publishing.
- **Dual Mode Architecture**:
  - **Local Demo Mode (`BLOODBRIDGE_MODE=local`)**: Persistent JSON datastore at `instance/demo_data.json` + local SNS simulation (zero AWS credentials needed).
  - **AWS Live Mode (`BLOODBRIDGE_MODE=aws`)**: Real **Amazon DynamoDB** + **Amazon SNS** via Boto3's default credential provider chain (IAM Role / Instance Profile on EC2).
  - **Auto Mode (`BLOODBRIDGE_MODE=auto`)**: Uses AWS DynamoDB/SNS when valid IAM credentials and tables are reachable; otherwise safely falls back to Local Demo Mode.

---

## 📸 Project Screenshots

### Dashboard (Command Center)
![BloodBridge Dashboard](screenshots/01-dashboard.png)

### Compatible Donor Search (Tirupati)
![Compatible Donor Search](screenshots/02-donors-search.png)

### Blood Requests Management
![Blood Requests Management](screenshots/03-requests-list.png)

### Request Tracking & Same-City Blood Banks
![Request Tracking](screenshots/04-request-tracking.png)

### Partner Hospitals & Live Blood Bank Stock
![Hospitals and Blood Bank Stock](screenshots/05-hospitals-stock.png)

### Amazon SNS Notification Center
![Amazon SNS Notification Center](screenshots/06-sns-alerts.png)

### Mobile Responsive View
<p align="center">
  <img src="screenshots/07-mobile-view.png" alt="Mobile Responsive View" width="320" />
</p>

---

## ☁️ AWS Services Screenshots

### Amazon DynamoDB — 4 Active Tables (`ap-south-1`, On-Demand)
![Amazon DynamoDB Tables](screenshots/aws-01-dynamodb-tables.png)

### Amazon SNS — Emergency Alerts Topic (`bloodbridge-emergency-alerts`)
![Amazon SNS Topic](screenshots/aws-02-sns-topic.jpg)

### AWS IAM — Least-Privilege Policy (`BloodBridgeLeastPrivilegePolicy`)
![AWS IAM Policy](screenshots/aws-03-iam-policy.png)

### AWS IAM — EC2 Instance Profile Role (`BloodBridgeEC2Role`)
![AWS IAM Role](screenshots/aws-04-iam-role.jpg)

### Amazon EC2 — Live Server (`BloodBridge-Server-v2`, `t3.micro`, IAM Role Attached)
![Amazon EC2 Instance](screenshots/aws-05-ec2-instance.jpg)

### Amazon EC2 — Security Group Inbound Rules (SSH, 5000, HTTP, HTTPS)
![Amazon EC2 Security Group](screenshots/aws-06-ec2-security-group.png)

---

## 4. Technology Stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3.12, Flask 3.x, Gunicorn |
| AWS SDK | Boto3 & Botocore (default IAM credential chain) |
| Database | Amazon DynamoDB (AWS Mode) / Persistent JSON (Local Demo Mode) |
| Notifications | Amazon SNS (AWS Mode) / Simulated SNS Log (Local Demo Mode) |
| Hosting | Amazon EC2 (Linux / Ubuntu or Amazon Linux 2023) |
| Security & Access | AWS IAM Roles & EC2 Instance Profiles (least privilege) |
| Frontend | HTML5, CSS3 (Responsive Grid/Flexbox), Vanilla JavaScript |

---

## 5. Project Folder Structure

```text
BloodBridge/
├── app.py                   # Single-file Flask backend + DynamoDB/SNS/Local stores
├── requirements.txt         # Python dependencies
├── iam-policy.json          # Least-privilege IAM policy template for EC2 role
├── .env.example             # Non-secret environment variable template
├── .gitignore
├── README.md
├── templates/
│   ├── base.html            # Shared navbar, mode pill, toast container, footer
│   ├── index.html           # Command Center Dashboard
│   ├── donors.html          # Donor Directory & Emergency Search
│   ├── requests.html        # Blood Requests Management
│   ├── request_detail.html  # Request Tracking Stepper & Matching Donors
│   ├── hospitals.html       # Hospitals & Blood Bank Stock
│   └── notifications.html   # SNS Notification Center
├── static/
│   ├── css/style.css        # Responsive healthcare UI design system
│   ├── js/script.js         # API integration, filters, modals, toasts
│   └── images/
│       ├── logo.svg         # Brand mark
│       └── hero-network.svg # Hero network illustration
└── instance/
    └── demo_data.json       # Persistent local demo datastore
```

---

## 6. Application Architecture

```text
[Browser: HTML5 / CSS3 / JS]
          │
          ▼  (REST JSON / HTTP)
[Amazon EC2 — Flask (app.py) via Gunicorn]
          │  (IAM Instance Profile — zero hardcoded keys)
          ├──► [Amazon DynamoDB]
          │      • BloodBridge_Donors
          │      • BloodBridge_Requests
          │      • BloodBridge_Hospitals
          │      • BloodBridge_Notifications
          └──► [Amazon SNS]
                 • bloodbridge-emergency-alerts (Email / SMS subscribers)
```

---

## 7. Amazon DynamoDB Table Design

| Table Name (Env Var) | Partition Key | Sort Key | Key Attributes |
| --- | --- | --- | --- |
| `BloodBridge_Donors` (`DYNAMODB_DONORS_TABLE`) | `donor_id` (S) | — | `full_name`, `blood_group`, `city`, `state`, `phone`, `email`, `age`, `weight_kg`, `availability`, `last_donation_date`, `donations_count`, `sns_subscribed`, `created_at`, `updated_at` |
| `BloodBridge_Requests` (`DYNAMODB_REQUESTS_TABLE`) | `request_id` (S) | — | `patient_ref`, `hospital_id`, `hospital_name`, `requested_by`, `blood_group`, `units_needed`, `units_fulfilled`, `city`, `urgency`, `status`, `required_by`, `contact_phone`, `notes`, `matched_donor_ids` (L), `accepted_donor_id`, `accepted_donor_name`, `status_history` (L), `created_at`, `updated_at` |
| `BloodBridge_Hospitals` (`DYNAMODB_HOSPITALS_TABLE`) | `hospital_id` (S) | — | `name`, `city`, `state`, `address`, `phone`, `email`, `license_no`, `emergency_24x7`, `blood_stock` (M), `created_at`, `updated_at` |
| `BloodBridge_Notifications` (`DYNAMODB_NOTIFICATIONS_TABLE`) | `notification_id` (S) | `created_at` (S) | `event_type`, `subject`, `message`, `channel`, `topic_arn`, `request_id`, `donor_id`, `blood_group`, `city`, `recipients_count`, `sns_message_id`, `status` |

### AWS CLI Table Creation Commands

```bash
export AWS_REGION=ap-south-1

aws dynamodb create-table \
  --table-name BloodBridge_Donors \
  --attribute-definitions AttributeName=donor_id,AttributeType=S \
  --key-schema AttributeName=donor_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST --region $AWS_REGION

aws dynamodb create-table \
  --table-name BloodBridge_Requests \
  --attribute-definitions AttributeName=request_id,AttributeType=S \
  --key-schema AttributeName=request_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST --region $AWS_REGION

aws dynamodb create-table \
  --table-name BloodBridge_Hospitals \
  --attribute-definitions AttributeName=hospital_id,AttributeType=S \
  --key-schema AttributeName=hospital_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST --region $AWS_REGION

aws dynamodb create-table \
  --table-name BloodBridge_Notifications \
  --attribute-definitions AttributeName=notification_id,AttributeType=S AttributeName=created_at,AttributeType=S \
  --key-schema AttributeName=notification_id,KeyType=HASH AttributeName=created_at,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST --region $AWS_REGION
```

---

## 8. IAM Role & Permission Requirements

BloodBridge **never** stores `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY` in code, `.env`, or frontend files. On Amazon EC2, attach an IAM Role (`BloodBridgeEC2Role`) via an **Instance Profile**.

1. Replace `ACCOUNT_ID` and region in [`iam-policy.json`](iam-policy.json).
2. Create an IAM policy named `BloodBridgeLeastPrivilegePolicy` from `iam-policy.json`.
3. Create an IAM role for **EC2** trusted entity (`ec2.amazonaws.com`) and attach `BloodBridgeLeastPrivilegePolicy`.
4. Attach the role to your EC2 instance (`Actions → Security → Modify IAM role`).

Required permissions:
- DynamoDB: `DescribeTable`, `GetItem`, `PutItem`, `UpdateItem`, `DeleteItem`, `Query`, `Scan` scoped strictly to the 4 `BloodBridge_*` tables.
- SNS: `Publish` scoped strictly to the `bloodbridge-emergency-alerts` topic ARN.

---

## 9. Amazon SNS Topic Configuration

```bash
# 1. Create the SNS topic
aws sns create-topic --name bloodbridge-emergency-alerts --region ap-south-1

# 2. Subscribe an email or SMS endpoint for emergency testing
aws sns subscribe \
  --topic-arn arn:aws:sns:ap-south-1:ACCOUNT_ID:bloodbridge-emergency-alerts \
  --protocol email \
  --notification-endpoint coordinator@hospital.example.org \
  --region ap-south-1
```

Confirm the subscription link sent to the email inbox. Set the returned ARN as `SNS_TOPIC_ARN`.

---

## 10. Environment Variable Configuration

Only **non-secret** configuration values are stored in `.env` (see `.env.example`):

| Variable | Default | Description |
| --- | --- | --- |
| `BLOODBRIDGE_MODE` | `local` | `local` (JSON + simulated SNS), `aws` (DynamoDB + SNS), or `auto` |
| `AWS_REGION` | `ap-south-1` | AWS Region for DynamoDB & SNS |
| `DYNAMODB_DONORS_TABLE` | `BloodBridge_Donors` | Donors table name |
| `DYNAMODB_REQUESTS_TABLE` | `BloodBridge_Requests` | Requests table name |
| `DYNAMODB_HOSPITALS_TABLE` | `BloodBridge_Hospitals` | Hospitals table name |
| `DYNAMODB_NOTIFICATIONS_TABLE` | `BloodBridge_Notifications` | Notifications table name |
| `SNS_TOPIC_ARN` | *(empty in local)* | ARN of `bloodbridge-emergency-alerts` |
| `PORT` | `5000` | Flask listen port |
| `FLASK_DEBUG` | `false` | Keep `false` in production |

---

## 11. Local Installation & Running

### Windows (PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python app.py
```

### Linux / macOS
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python app.py
```

Open **http://127.0.0.1:5000** in your browser.

---

## 12. AWS EC2 Deployment Steps

1. Launch an **Amazon Linux 2023** or **Ubuntu 22.04/24.04** EC2 instance (`t3.micro` or `t3.small`).
2. Configure Security Group inbound rules:
   - `SSH (22)` restricted to your IP.
   - `HTTP (80)` / `HTTPS (443)` (or `5000` for direct testing).
3. Attach the **IAM Instance Profile** (`BloodBridgeEC2Role`) created in Section 8.
4. Create the 4 DynamoDB tables (Section 7) and SNS topic (Section 9).
5. SSH into the instance and deploy:
   ```bash
   sudo dnf install -y python3 python3-pip git   # Ubuntu: sudo apt install -y python3-venv python3-pip git
   git clone <your-repo-url> BloodBridge && cd BloodBridge
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
6. Create `.env` with `BLOODBRIDGE_MODE=aws`, your `AWS_REGION`, table names, and `SNS_TOPIC_ARN`.
7. Start with **Gunicorn** (and optionally front with Nginx on port 80):
   ```bash
   gunicorn --bind 0.0.0.0:5000 --workers 2 --timeout 60 app:app
   ```
8. For production persistence, create a `systemd` unit (`/etc/systemd/system/bloodbridge.service`) to auto-restart Gunicorn on reboot.

---

## 13. Testing Instructions

Check system health and active mode:
```bash
curl http://127.0.0.1:5000/api/health
```

Core REST endpoints:
- `GET /api/dashboard` — KPIs, matrix, recent requests/alerts
- `GET/POST /api/donors` · `GET/PUT/DELETE /api/donors/<id>` · `PATCH /api/donors/<id>/availability`
- `GET/POST /api/requests` · `GET/PUT/DELETE /api/requests/<id>` · `POST /api/requests/<id>/match` · `PATCH /api/requests/<id>/status` · `POST /api/requests/<id>/alert`
- `GET/POST /api/hospitals` · `GET/PUT/DELETE /api/hospitals/<id>` · `PATCH /api/hospitals/<id>/stock`
- `GET /api/notifications` · `POST /api/notifications/test`

End-to-end manual checklist:
1. Open `/` and verify KPIs, blood group matrix, requests table, SNS feed, and compatibility chart load.
2. Register a donor on `/donors`, toggle availability, search with compatibility matching, edit, and verify persistence across restart.
3. Raise a blood request on `/requests`, verify auto-matching and SNS notification creation.
4. Track the request on `/requests/<id>`, send a direct alert, accept as a donor, mark fulfilled, and verify donor cooldown & donation count increment.
5. Update blood stock on `/hospitals` with `−`/`+` buttons.
6. Broadcast a test emergency alert on `/notifications` and inspect the logged event.

> **Note:** Local Demo Mode has been tested directly. Real AWS DynamoDB/SNS execution requires provisioning the tables, topic, and IAM role in your AWS account and setting `BLOODBRIDGE_MODE=aws`.
