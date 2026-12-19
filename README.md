# Wayfinder — real-time bus tracking

Wayfinder is a beginner-friendly Flask application for publishing bus GPS updates, finding the nearest configured stop, estimating arrival time, storing tracking history, and sending stop-specific email alerts. The interface is responsive and all HTML, CSS, and JavaScript live in `templates/index.html`; no `static/` directory is used.
The highlighted hero uses an optimized travel collage from `assets/wayfinder-journey.jpg`, served by Flask at `/media/journey`.

## What is included

- **Live fleet dashboard:** browser polls `/api/buses` every 7 seconds and updates bus cards and map markers without a page reload.
- **Phone GPS reporting:** an assigned driver can explicitly start/stop browser geolocation from a secure HTTPS page. The phone submits its coordinates every 7 seconds to `/api/gps-update` using the signed-in session and CSRF protection; no device API key is placed in frontend code.
- **Demo GPS:** signed-in users can start/stop a clearly labeled local simulation when no GPS device is available. Demo updates are disabled in AWS mode.
- **Vehicle-number tracking:** look up an exact vehicle ID, focus its map marker, and isolate its live ETA/location card.
- **Interactive map:** live vehicle/stop markers use Leaflet and OpenStreetMap tiles (internet access is needed for map assets).
- **Indian demo network:** sample stops in Kadapa, Kurnool, Tirupati, Nellore, Vijayawada, Hyderabad, Bangalore, and Chennai, plus illustrative intercity bus corridors.
- **Bus type guide:** a static, non-personalized guide compares seating/comfort categories, coach classes, and APSRTC service tiers.
- **Trip planner:** required From/To dropdowns search the Flask `/api/trips` endpoint, which validates stop IDs and matches live vehicles against their published ordered stop sequences.
- **Seat-count booking API:** authenticated users can reserve seats against bus inventory, list their own tickets, and cancel a booking. Reservations are atomic; payments and seat maps are not included.
- **Operator API:** allowlisted operator accounts can manage configured stops, routes, and buses through protected JSON endpoints.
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

Set the secrets and the comma-separated operator account allowlist in `.env` before running. The email in `ADMIN_EMAILS` must have a Wayfinder account. For example, generate secrets with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Export the variables in your shell (or use your preferred environment-file loader; the app deliberately does not load `.env` implicitly):

```bash
export USE_AWS=false
export FLASK_SECRET_KEY='paste-a-random-value'
export GPS_API_KEY='paste-a-different-random-value'
export ADMIN_EMAILS='operator@example.com'
export BUS_DRIVER_ASSIGNMENTS='operator@example.com=BUS-104'
python app.py
```

Visit <http://127.0.0.1:5000>, create an account with a password of at least 12 characters, then sign in as an email assigned in `BUS_DRIVER_ASSIGNMENTS` to use phone GPS. Geolocation works on `localhost` for development and on public sites only over HTTPS. Demo mode is only for local evaluation, not production: user accounts, subscriptions and GPS history are not durable.

## DynamoDB design

Create these eight tables in the AWS Console in the same region as the EC2 instance. Use the exact primary-key attribute names and types below. Do not add a sort key where the table says “none.”

| Table | Partition key | Sort key | Purpose |
|---|---|---|---|
| `CityBusUsers` | `email` (String) | — | Email, password hash, and optional `home_stop_id` |
| `CityBusStops` | `stop_id` (String) | — | Stop name and coordinates |
| `CityBusVehicles` | `bus_id` (String) | — | Latest position, speed, nearest stop, ETA, and optional ordered `stop_sequence` |
| `CityBusTrackingHistory` | `bus_id` (String) | `recorded_at` (String) | Append-only GPS samples for each bus |
| `CityBusStopSubscriptions` | `stop_id` (String) | `email` (String) | Favorite and alert preferences, radius, and per-user SNS subscription |
| `CityBusServiceReports` | `stop_id` (String) | `reported_at` (String) | Commuter-submitted delay/crowding/service reports |
| `CityBusRoutes` | `route_id` (String) | — | Ordered stop IDs shared by buses assigned to a route |
| `CityBusBookings` | `email` (String) | `booking_id` (String) | User booking records; supports queries for one user's tickets |

Use **On-demand** capacity to start. For production, consider DynamoDB point-in-time recovery for account/stop/vehicle data and a TTL attribute on historical samples if you want automatic retention. Back up or expire history according to your local retention requirements; this starter intentionally does not delete history automatically.

### Create each table in the AWS Console

1. Open **DynamoDB → Tables → Create table**.
2. Enter the table name from the design above.
3. Enter its partition key name and select **String**. If listed, also add the sort key and select **String**.
4. Choose **Customize settings**, select **On-demand** capacity, and create the table.
5. Repeat for all eight tables. Wait until each table is **Active**.
6. Open `CityBusStops` → **Explore table items** → **Create item**. Add each configured stop with `stop_id` (String), `name` (String), `latitude` (Number), and `longitude` (Number). Example:

```json
{
  "stop_id": "STP-001",
  "name": "Kadapa Bus Stand",
  "latitude": 14.4673,
  "longitude": 78.8242
}
```

Add one item per stop. The local demo uses the following stop IDs, names, and example coordinates. For AWS mode, create/update each item in `CityBusStops` with these IDs and exact names so that the dropdowns and vehicle `stop_sequence` values match. Replace sample coordinates with operator-verified terminal coordinates for production.

| `stop_id` | Stop name | Latitude | Longitude |
|---|---|---:|---:|
| `STP-001` | Kadapa Bus Stand | 14.4673 | 78.8242 |
| `STP-002` | Kurnool Bus Station | 15.8281 | 78.0373 |
| `STP-003` | Tirupati Bus Stand | 13.6288 | 79.4192 |
| `STP-004` | Nellore Bus Stand | 14.4426 | 79.9865 |
| `STP-005` | Vijayawada Bus Station | 16.5062 | 80.6480 |
| `STP-006` | Hyderabad Bus Station | 17.3783 | 78.4804 |
| `STP-007` | Bangalore Bus Station | 12.9770 | 77.5726 |
| `STP-008` | Chennai Bus Stand | 13.0694 | 80.2048 |

Nearest-stop calculations require valid coordinates. For trip search in AWS mode, each vehicle item must also have a `stop_sequence` array of these stop IDs in the order the bus serves them.

Create one item per route in `CityBusRoutes`. Example:

```json
{
  "route_id": "KDP-HYD",
  "name": "Kadapa–Kurnool–Tirupati",
  "stop_sequence": ["STP-001", "STP-002", "STP-003"]
}
```

For booking, each bus needs integer `seat_capacity` and `available_seats` attributes, with the latter initialized to the former. Existing buses without inventory can be updated by an operator through `PUT /api/admin/buses/<bus_id>`.

## AWS configuration and IAM

1. Choose an AWS region and create the tables above in that region.
2. Create an EC2 instance role (IAM role with **EC2** as the trusted service), then attach a least-privilege policy. Substitute your AWS account ID and region:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query", "dynamodb:Scan", "dynamodb:TransactWriteItems"],
      "Resource": [
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusUsers",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusStops",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusVehicles",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusTrackingHistory",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusStopSubscriptions",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusServiceReports",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusRoutes",
        "arn:aws:dynamodb:REGION:ACCOUNT_ID:table/CityBusBookings"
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
TRUST_PROXY=true
BUS_DRIVER_ASSIGNMENTS=driver@example.com=BUS-104
ADMIN_EMAILS=operator@example.com,another-operator@example.com
```

The table names can be overridden with `DDB_USERS_TABLE`, `DDB_STOPS_TABLE`, `DDB_BUSES_TABLE`, `DDB_HISTORY_TABLE`, `DDB_SUBSCRIPTIONS_TABLE`, `DDB_REPORTS_TABLE`, `DDB_ROUTES_TABLE`, and `DDB_BOOKINGS_TABLE`. `ADMIN_EMAILS` is a comma-separated allowlist of existing account emails; if unset, all operator APIs are denied. In AWS mode the process refuses to start without `FLASK_SECRET_KEY` and `GPS_API_KEY`. For production, load these from a protected service configuration or secret manager, not a checked-in file.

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

The browser never receives `GPS_API_KEY`. For phone reporting, set `BUS_DRIVER_ASSIGNMENTS=email@example.com=BUS-104` (comma-separate multiple `email=bus_id` pairs), create that account, and sign in on the bus phone. The page asks for location permission and sends the assigned vehicle's coordinates with the session CSRF token. A browser session can only update its assigned bus; hardware and server clients continue using `X-API-Key`. The `/api/demo/gps-update` endpoint is authenticated and is available only in local demo mode.

Location permission is denied on ordinary public HTTP pages by modern browsers. Deploy behind a public HTTPS hostname with a valid certificate; `localhost` is a browser-secure exception but is not reachable by external phones.

`GET /api/trips?from_stop_id=STP-001&to_stop_id=STP-002` searches the configured stop and vehicle records in the current data store. It returns HTTP 400 for missing, identical, or unknown stop IDs; otherwise it returns buses whose ordered `stop_sequence` includes the From stop before the To stop. The dropdowns submit stop IDs (not free-text labels) and the form prevents choosing the same stop twice.

The From/To dropdowns are built from configured stop records, so adding a stop with the operator API makes it available for trip search. Add route records and assign buses to them to make new routes searchable. Route records take precedence over a bus's legacy `stop_sequence`.

### Booking API

These endpoints require a signed-in account. POST and DELETE requests also require `X-CSRF-Token` set to the session's CSRF token (available in the page's hidden `csrf_token` form inputs).

- `GET /api/bookings` lists the signed-in user's bookings.
- `POST /api/bookings` creates a confirmed reservation and atomically reduces the selected bus's `available_seats`.
- `DELETE /api/bookings/<booking_id>` cancels that user's booking and restores the reserved seats.

Example request:

```json
{
  "bus_id": "BUS-104",
  "from_stop_id": "STP-001",
  "to_stop_id": "STP-002",
  "passenger_name": "Asha Kumar",
  "passenger_count": 2
}
```

Bookings are reservations only: no payment, fare calculation, or seat-number selection is implemented. A bus cannot be removed while it has active reservations. Each user can only list or cancel their own bookings.

### Operator API

All `/api/admin/*` endpoints require a signed-in email listed in `ADMIN_EMAILS`. Mutating requests require the same `X-CSRF-Token` header described above.

| Method and path | Purpose |
|---|---|
| `GET/POST /api/admin/stops` | List or add configured stops |
| `GET/PUT/DELETE /api/admin/stops/<stop_id>` | Read, update, or remove a stop; referenced stops cannot be deleted |
| `GET/POST /api/admin/routes` | List or add routes using ordered `stop_sequence` stop IDs |
| `GET/PUT/DELETE /api/admin/routes/<route_id>` | Read, update, or remove a route; routes assigned to buses cannot be deleted |
| `GET/POST /api/admin/buses` | List buses or register a bus with its route, GPS position, and seat capacity |
| `GET/PUT/DELETE /api/admin/buses/<bus_id>` | Read, update bus route/position/capacity, or remove a bus without active bookings |

Admin create/update operations accept JSON. Route sequences must contain 2–100 unique configured stop IDs. Stop and bus coordinates are range-checked; bus capacity is limited to 1–500 seats. GPS feeds continue to update positions through the separate API-key-protected `/api/gps-update` endpoint.

The planner's boarding and ride times use straight-line distances and reported speed; they are starter estimates, not road-network/traffic-aware predictions. The Indian demo corridors (Kadapa–Kurnool–Hyderabad, Hyderabad–Kurnool–Bangalore, Tirupati–Kadapa–Kurnool, Chennai–Nellore–Tirupati, and Vijayawada–Nellore–Kadapa) are illustrative only, not live operator schedules. Replace sample routes and GPS positions with verified operator route data and real vehicle feeds before presenting them as actual services.

## Deploy on Amazon EC2

1. Launch a supported Linux EC2 instance in the same region as DynamoDB/SNS, with the IAM role above. Allow inbound HTTPS (443) through a security group; avoid exposing the Flask/Gunicorn port publicly.
2. Install Python 3.9 or later, clone/copy this project, create a virtual environment, and install `requirements.txt`.
3. Configure the environment variables and run Gunicorn bound to loopback, for example:

   ```bash
   gunicorn --workers 2 --bind 127.0.0.1:8000 app:app
   ```

4. Configure Nginx (or an AWS load balancer) as an HTTPS reverse proxy to `127.0.0.1:8000`, and enable `COOKIE_SECURE=true`. Use a process manager such as systemd to restart Gunicorn after host reboots.
   When Nginx terminates TLS, pass `X-Forwarded-Proto $scheme` to Gunicorn and set `TRUST_PROXY=true`; this enables Flask to recognize the externally secure request. The app refuses trusted-proxy mode unless `FLASK_SECRET_KEY`, `GPS_API_KEY`, and `COOKIE_SECURE=true` are configured. Never expose the Gunicorn port directly to the internet.
   A minimal Nginx location includes:

   ```nginx
   location / {
       proxy_pass http://127.0.0.1:8000;
       proxy_set_header Host $host;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto $scheme;
   }
   ```
5. Put the instance in private subnets where practical and use an HTTPS load balancer for public access. For varying demand, place stateless instances behind an Application Load Balancer and an EC2 Auto Scaling group. Store `FLASK_SECRET_KEY` consistently across instances so signed sessions remain valid. DynamoDB on-demand capacity scales request throughput; monitor its throttling and SNS delivery metrics.
6. Validate the health of the site, then send a GPS test update. Check DynamoDB `CityBusVehicles` and `CityBusTrackingHistory`; confirm an SNS subscription email and test an alert with a bus position inside the subscriber's selected radius.

## Security and production notes

- Passwords use Werkzeug's salted PBKDF2-SHA256 password-hashing implementation; only a password hash is stored.
- Browser forms use a session-bound CSRF token. Sessions are signed, HTTP-only, SameSite=Lax, and can be marked Secure with `COOKIE_SECURE=true`.
- Device GPS ingestion requires an `X-API-Key` and validates its input. The authenticated phone page uses a separate CSRF-protected session path to avoid exposing that key. Use TLS, rotate the key, and consider a gateway, rate limiting, request signatures, and per-device credentials for a public production API.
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
