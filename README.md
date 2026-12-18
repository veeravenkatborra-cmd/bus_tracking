# Wayfinder — real-time bus tracking

Wayfinder is a beginner-friendly Flask application for publishing bus GPS updates, finding the nearest configured stop, estimating arrival time, storing tracking history, and sending stop-specific email alerts. The interface is responsive and all HTML, CSS, and JavaScript live in `templates/index.html`; no `static/` directory is used.
The highlighted hero uses an optimized travel collage from `assets/wayfinder-journey.jpg`, served by Flask at `/media/journey`.

## What is included

- **Live fleet dashboard:** browser polls `/api/buses` every 15 seconds.
- **Vehicle-number tracking:** look up an exact vehicle ID, focus its map marker, and isolate its live ETA/location card.
- **Interactive map:** live vehicle/stop markers use Leaflet and OpenStreetMap tiles (internet access is needed for map assets).
- **Bus type guide:** a static, non-personalized guide compares seating/comfort categories, coach classes, and APSRTC service tiers.
- **Trip planner:** finds live vehicles whose published stop sequence includes the selected origin and destination.
- **Personalization:** save favorite stops and set email alert radii independently to 0.5, 1, or 2 km.
- **Account and location settings:** a dedicated gradient sign-in screen; signed-in users can save a home stop or use browser geolocation to suggest the closest configured stop. Only the chosen stop ID is saved, not the device coordinates.
- **Accessibility:** keyboard skip navigation, reduced-motion support, and persistent high-contrast / larger-text toggles.
- **Community updates:** signed-in commuters can share delays, crowding, and service issues. Breakdown, collision, medical emergency, and unsafe-condition reports require a vehicle number and are highlighted as urgent in-app; reports are unverified and do not contact emergency services or operators.
- **GPS REST endpoint:** `POST /api/gps-update` accepts authenticated JSON coordinates.
- **Nearest stop and ETA:** great-circle distance (Haversine) and a speed-based estimate.
- **Accounts:** Werkzeug password hashes (never plaintext passwords), signed Flask sessions, CSRF checks on browser forms, secure cookie options.
- **Account creation:** dedicated sign-up page with email validation, matching password confirmation, 12-character minimum, and useful duplicate/storage error feedback.
- **Stop alerts:** users subscribe to individual stops; in AWS mode personal SNS topics send email when a bus crosses each user's chosen radius.
- **Local demo:** sample buses and stops let you try the site without AWS. Demo data and accounts are in memory and reset at server restart.
- **AWS mode:** Boto3 integrations for DynamoDB and SNS. The application does not create database tables; create them as described below.

## Run locally

Requires Python 3.9 or later.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Set two random values in `.env` before running. For example, generate values with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Export the variables in your shell (or use your preferred environment-file loader; the app deliberately does not load `.env` implicitly):

```bash
export USE_AWS=false
export FLASK_SECRET_KEY='paste-a-random-value'
export GPS_API_KEY='paste-a-different-random-value'
python app.py
```

Visit <http://127.0.0.1:5000>, create an account with a password of at least 12 characters, then use **Move a demo bus** to exercise tracking. Demo mode is only for local evaluation, not production: user accounts, subscriptions and GPS history are not durable.

## DynamoDB design

Create these six tables in the AWS Console in the same region as the EC2 instance. Use the exact primary-key attribute names and types below. Do not add a sort key where the table says “none.”

| Table | Partition key | Sort key | Purpose |
|---|---|---|---|
| `CityBusUsers` | `email` (String) | — | Email, password hash, and optional `home_stop_id` |
| `CityBusStops` | `stop_id` (String) | — | Stop name and coordinates |
| `CityBusVehicles` | `bus_id` (String) | — | Latest position, speed, nearest stop, ETA, and optional ordered `stop_sequence` |
| `CityBusTrackingHistory` | `bus_id` (String) | `recorded_at` (String) | Append-only GPS samples for each bus |
| `CityBusStopSubscriptions` | `stop_id` (String) | `email` (String) | Favorite and alert preferences, radius, and per-user SNS subscription |
| `CityBusServiceReports` | `stop_id` (String) | `reported_at` (String) | Commuter-submitted delay/crowding/service reports |

Use **On-demand** capacity to start. For production, consider DynamoDB point-in-time recovery for account/stop/vehicle data and a TTL attribute on historical samples if you want automatic retention. Back up or expire history according to your local retention requirements; this starter intentionally does not delete history automatically.

### Create each table in the AWS Console

1. Open **DynamoDB → Tables → Create table**.
2. Enter the table name from the design above.
3. Enter its partition key name and select **String**. If listed, also add the sort key and select **String**.
4. Choose **Customize settings**, select **On-demand** capacity, and create the table.
5. Repeat for all six tables. Wait until each table is **Active**.
6. Open `CityBusStops` → **Explore table items** → **Create item**. Add at least one stop with `stop_id` (String), `name` (String), `latitude` (Number), and `longitude` (Number). Example:

```json
{
  "stop_id": "STP-001",
  "name": "Kadapa Bus Stand",
  "latitude": 14.4673,
  "longitude": 78.8242
}
```

Add one item per stop. Choose coordinates for your service area. Stop coordinates are required for nearest-stop calculations.

## AWS configuration and IAM

1. Choose an AWS region and create the tables above in that region.
2. Create an EC2 instance role (IAM role with **EC2** as the trusted service), then attach a least-privilege policy. Substitute your AWS account ID and region:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query", "dynamodb:Scan"],
      "Resource": [
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusUsers",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusStops",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusVehicles",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusTrackingHistory",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusStopSubscriptions",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusServiceReports"
      ]
    },
    {
      "Effect": "Allow",
      "Action": ["sns:CreateTopic", "sns:Subscribe", "sns:Unsubscribe", "sns:Publish"],
      "Resource": "arn:aws:sns:REGION:ACCOUNT_ID:wayfinder-alert-*"
    }
  ]
}
```

If you later add a DynamoDB index, scope its permissions to the specific index. Attach the role to EC2 using **Actions → Security → Modify IAM role**. Boto3 automatically gets temporary credentials from the instance profile; do not put long-lived AWS access keys in the source code or on the instance.

3. Set the following environment variables for the application process:

```text
USE_AWS=true
AWS_REGION=your-region
FLASK_SECRET_KEY=<random secret, kept private>
GPS_API_KEY=<separate random API key for GPS devices>
COOKIE_SECURE=true
```

The table names can be overridden with `DDB_USERS_TABLE`, `DDB_STOPS_TABLE`, `DDB_BUSES_TABLE`, `DDB_HISTORY_TABLE`, `DDB_SUBSCRIPTIONS_TABLE`, and `DDB_REPORTS_TABLE`. In AWS mode the process refuses to start without `FLASK_SECRET_KEY` and `GPS_API_KEY`. For production, load these from a protected service configuration or secret manager, not a checked-in file.

4. After a user subscribes to a stop, Amazon SNS emails them a confirmation link. The user must confirm before SNS delivers alerts. SNS topics are created per user-stop preference using the `wayfinder-alert-*` name and their ARN is saved in `CityBusStopSubscriptions`.
5. Ensure your AWS account and region are configured for SNS email delivery as required by your organization. Emails are issued when a bus crosses into each subscriber’s selected radius, not on every GPS ping.

## GPS API

Send a JSON request to the deployed instance:

```bash
curl -X POST https://YOUR_HOST/api/gps-update \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: YOUR_GPS_API_KEY' \
  -d '{
    "bus_id": "BUS-104",
    "route_id": "KDP-HYD",
    "latitude": 15.5,
    "longitude": 78.14,
    "speed_kmh": 62,
    "stop_sequence": ["STP-001", "STP-002", "STP-003"]
  }'
```

Required: `bus_id`, `latitude`, `longitude`. Optional: `route_id`, `speed_kmh` (0–160 km/h; defaults to 20), and `stop_sequence` (ordered list of configured stop IDs). Coordinates and stop IDs are validated. A successful response contains the stored bus item, nearest-stop details, ETA, and `updated_at`. The ETA uses a minimum assumed speed of 5 km/h when a vehicle reports stopped. Errors return JSON and an appropriate HTTP status.

`GET /api/buses` and `GET /api/reports` return latest vehicle and public report data. Keep the GPS API key private; rotate it if exposed. Place the service behind HTTPS and a production WSGI server.

The trip planner only shows vehicles with a published `stop_sequence` containing the origin followed by the destination. Its boarding and ride times use straight-line distances and reported speed; it is a useful starter estimate, not a road-network/traffic-aware prediction. The sample demo bus sequences are illustrative and should be replaced with actual operator route data.

## Deploy on Amazon EC2

1. Launch a supported Linux EC2 instance in the same region as DynamoDB/SNS, with the IAM role above. Allow inbound HTTPS (443) through a security group; avoid exposing the Flask/Gunicorn port publicly.
2. Install Python 3.9 or later, clone/copy this project, create a virtual environment, and install `requirements.txt`.
3. Configure the environment variables and run Gunicorn bound to loopback, for example:

   ```bash
   gunicorn --workers 2 --bind 127.0.0.1:8000 app:app
   ```

4. Configure Nginx (or an AWS load balancer) as an HTTPS reverse proxy to `127.0.0.1:8000`, and enable `COOKIE_SECURE=true`. Use a process manager such as systemd to restart Gunicorn after host reboots.
5. Put the instance in private subnets where practical and use an HTTPS load balancer for public access. For varying demand, place stateless instances behind an Application Load Balancer and an EC2 Auto Scaling group. Store `FLASK_SECRET_KEY` consistently across instances so signed sessions remain valid. DynamoDB on-demand capacity scales request throughput; monitor its throttling and SNS delivery metrics.
6. Validate the health of the site, then send a GPS test update. Check DynamoDB `CityBusVehicles` and `CityBusTrackingHistory`; confirm an SNS subscription email and test an alert with a bus position inside the subscriber's selected radius.

## Security and production notes

- Passwords use Werkzeug's salted PBKDF2-SHA256 password-hashing implementation; only a password hash is stored.
- Browser forms use a session-bound CSRF token. Sessions are signed, HTTP-only, SameSite=Lax, and can be marked Secure with `COOKIE_SECURE=true`.
- The GPS ingestion endpoint requires an `X-API-Key` and validates its input. Use TLS, rotate the key, and consider a gateway, rate limiting, request signatures, and per-device credentials for a public production API.
- The app uses scans for dashboard, stop, and community report views because this starter targets a small deployment. For a large network, add geospatial/route indexes and time-bucketed report partitions rather than scanning DynamoDB.
- SNS messages are sent to each subscriber’s topic only when a bus crosses their chosen alert radius. Production systems should consider stronger deduplication under concurrent GPS updates, operational alert monitoring, and an event queue for reliable high-volume processing.
- Community reports are unverified user content. Add moderation, abuse controls, and an expiry/retention policy before public production use.
- Set a strong, private `FLASK_SECRET_KEY`; never run Flask's development server in production.

## Project layout

```text
app.py
assets/
  wayfinder-journey.jpg
templates/
  index.html
  login.html
  register.html
requirements.txt
.env.example
README.md
```
# bus_tracking
# bus_tracking
