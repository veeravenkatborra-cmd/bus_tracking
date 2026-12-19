import hashlib
import hmac
import math
import os
import secrets
import time
import threading
from datetime import datetime, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from flask import Flask, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix


TABLE_USERS = os.getenv("DDB_USERS_TABLE", "CityBusUsers")
TABLE_STOPS = os.getenv("DDB_STOPS_TABLE", "CityBusStops")
TABLE_BUSES = os.getenv("DDB_BUSES_TABLE", "CityBusVehicles")
TABLE_HISTORY = os.getenv("DDB_HISTORY_TABLE", "CityBusTrackingHistory")
TABLE_SUBSCRIPTIONS = os.getenv("DDB_SUBSCRIPTIONS_TABLE", "CityBusStopSubscriptions")
TABLE_REPORTS = os.getenv("DDB_REPORTS_TABLE", "CityBusServiceReports")
TABLE_ROUTES = os.getenv("DDB_ROUTES_TABLE", "CityBusRoutes")
TABLE_BOOKINGS = os.getenv("DDB_BOOKINGS_TABLE", "CityBusBookings")
ALERT_RADIUS_KM = 1.0
ALERT_RADII_KM = (0.5, 1.0, 2.0)
EMERGENCY_REPORT_TYPES = {
    "breakdown",
    "collision",
    "medical_emergency",
    "unsafe_condition",
}
REPORT_TYPES = {"delay", "crowded", "service_issue"} | EMERGENCY_REPORT_TYPES
MAX_REQUEST_BYTES = 32 * 1024
JOURNEY_IMAGE = Path(__file__).resolve().parent / "assets" / "wayfinder-journey.jpg"

DEMO_STOPS = [
    {"stop_id": "STP-001", "name": "Kadapa Bus Stand", "latitude": 14.4673, "longitude": 78.8242},
    {"stop_id": "STP-002", "name": "Kurnool Bus Station", "latitude": 15.8281, "longitude": 78.0373},
    {"stop_id": "STP-003", "name": "Tirupati Bus Stand", "latitude": 13.6288, "longitude": 79.4192},
    {"stop_id": "STP-004", "name": "Nellore Bus Stand", "latitude": 14.4426, "longitude": 79.9865},
    {"stop_id": "STP-005", "name": "Vijayawada Bus Station", "latitude": 16.5062, "longitude": 80.6480},
    {"stop_id": "STP-006", "name": "Hyderabad Bus Station", "latitude": 17.3783, "longitude": 78.4804},
    {"stop_id": "STP-007", "name": "Bangalore Bus Station", "latitude": 12.9770, "longitude": 77.5726},
    {"stop_id": "STP-008", "name": "Chennai Bus Stand", "latitude": 13.0694, "longitude": 80.2048},
]
DEMO_BUSES = [
    {
        "bus_id": "BUS-104",
        "route_id": "KDP-HYD",
        "latitude": 15.5,
        "longitude": 78.14,
        "speed_kmh": 62.0,
        "seat_capacity": 40,
        "available_seats": 40,
        "stop_sequence": ["STP-001", "STP-002", "STP-003"],
    },
    {
        "bus_id": "BUS-208",
        "route_id": "HYD-KNL-BLR",
        "latitude": 16.3,
        "longitude": 77.9,
        "speed_kmh": 65.0,
        "seat_capacity": 40,
        "available_seats": 40,
        "stop_sequence": ["STP-006", "STP-002", "STP-007"],
    },
    {
        "bus_id": "BUS-321",
        "route_id": "TPT-KDP-KNL",
        "latitude": 14.0,
        "longitude": 79.0,
        "speed_kmh": 58.0,
        "seat_capacity": 40,
        "available_seats": 40,
        "stop_sequence": ["STP-003", "STP-001", "STP-002"],
    },
    {
        "bus_id": "BUS-415",
        "route_id": "CHN-NLR-TPT",
        "latitude": 14.0,
        "longitude": 80.0,
        "speed_kmh": 60.0,
        "seat_capacity": 40,
        "available_seats": 40,
        "stop_sequence": ["STP-008", "STP-004", "STP-003"],
    },
    {
        "bus_id": "BUS-602",
        "route_id": "VJA-NLR-KDP",
        "latitude": 15.4,
        "longitude": 80.2,
        "speed_kmh": 62.0,
        "seat_capacity": 40,
        "available_seats": 40,
        "stop_sequence": ["STP-005", "STP-004", "STP-001"],
    },
]


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def distance_km(lat1, lon1, lat2, lon2):
    """Return great-circle distance using the Haversine formula."""
    radius = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    value = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return radius * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


class Store:
    """Small repository wrapper for local demo data or the configured AWS tables."""

    def __init__(self, use_aws):
        self.use_aws = use_aws
        self.local_users = {}
        self.local_buses = {}
        self.local_subscriptions = {}
        self.local_history = []
        self.local_reports = []
        self.local_routes = {}
        self.local_bookings = {}
        self.booking_lock = threading.RLock()
        if use_aws:
            region_name = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION")
            dynamodb = boto3.resource("dynamodb", region_name=region_name)
            self.dynamodb = dynamodb
            self.users = dynamodb.Table(TABLE_USERS)
            self.stops = dynamodb.Table(TABLE_STOPS)
            self.buses = dynamodb.Table(TABLE_BUSES)
            self.history = dynamodb.Table(TABLE_HISTORY)
            self.subscriptions = dynamodb.Table(TABLE_SUBSCRIPTIONS)
            self.reports = dynamodb.Table(TABLE_REPORTS)
            self.routes = dynamodb.Table(TABLE_ROUTES)
            self.bookings = dynamodb.Table(TABLE_BOOKINGS)
            self.sns = boto3.client("sns", region_name=region_name)
        else:
            self.local_stops = [dict(stop) for stop in DEMO_STOPS]
            for bus in DEMO_BUSES:
                self.update_bus(bus)
                self.local_routes.setdefault(bus["route_id"], {
                    "route_id": bus["route_id"],
                    "name": bus["route_id"],
                    "stop_sequence": list(bus["stop_sequence"]),
                })

    def get_user(self, email):
        if self.use_aws:
            return self.users.get_item(Key={"email": email}).get("Item")
        return self.local_users.get(email)

    def put_user(self, user):
        if self.use_aws:
            self.users.put_item(Item=user, ConditionExpression="attribute_not_exists(email)")
        else:
            if user["email"] in self.local_users:
                raise ValueError("An account with this email already exists.")
            self.local_users[user["email"]] = user

    def set_home_stop(self, email, stop_id):
        if self.use_aws:
            self.users.update_item(
                Key={"email": email},
                UpdateExpression="SET home_stop_id = :stop_id",
                ExpressionAttributeValues={":stop_id": stop_id},
            )
        else:
            self.local_users[email]["home_stop_id"] = stop_id

    def list_stops(self):
        if not self.use_aws:
            return [dict(stop) for stop in self.local_stops]
        items = []
        response = self.stops.scan()
        items.extend(response.get("Items", []))
        while "LastEvaluatedKey" in response:
            response = self.stops.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
            items.extend(response.get("Items", []))
        return [
            {
                key: float(value) if isinstance(value, Decimal) else value
                for key, value in item.items()
            }
            for item in items
        ]

    def get_stop(self, stop_id):
        if not self.use_aws:
            return next(
                (dict(stop) for stop in self.local_stops if stop["stop_id"] == stop_id),
                None,
            )
        item = self.stops.get_item(Key={"stop_id": stop_id}).get("Item")
        if not item:
            return None
        return {
            key: float(value) if isinstance(value, Decimal) else value
            for key, value in item.items()
        }

    def put_stop(self, stop):
        if self.use_aws:
            item = {
                key: Decimal(str(value)) if isinstance(value, float) else value
                for key, value in stop.items()
            }
            self.stops.put_item(Item=item)
            return
        for index, existing in enumerate(self.local_stops):
            if existing["stop_id"] == stop["stop_id"]:
                self.local_stops[index] = dict(stop)
                return
        self.local_stops.append(dict(stop))

    def delete_stop(self, stop_id):
        if self.use_aws:
            self.stops.delete_item(Key={"stop_id": stop_id})
            return
        self.local_stops = [
            stop for stop in self.local_stops if stop["stop_id"] != stop_id
        ]

    def list_buses(self):
        if not self.use_aws:
            return list(self.local_buses.values())
        items = []
        response = self.buses.scan()
        items.extend(response.get("Items", []))
        while "LastEvaluatedKey" in response:
            response = self.buses.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
            items.extend(response.get("Items", []))
        return [
            {
                key: float(value) if isinstance(value, Decimal) else value
                for key, value in item.items()
            }
            for item in items
        ]

    def get_bus(self, bus_id):
        if self.use_aws:
            item = self.buses.get_item(Key={"bus_id": bus_id}).get("Item")
            if not item:
                return None
            return {
                key: float(value) if isinstance(value, Decimal) else value
                for key, value in item.items()
            }
        return self.local_buses.get(bus_id)

    def update_bus(self, bus, inventory_action=None, expected_inventory=None):
        inventory_fields = {"seat_capacity", "available_seats"}
        if self.use_aws:
            item = {
                key: Decimal(str(value)) if isinstance(value, float) else value
                for key, value in bus.items()
                if key != "bus_id"
                and (inventory_action is not None or key not in inventory_fields)
            }
            names = {f"#field{index}": key for index, key in enumerate(item)}
            values = {
                f":value{index}": TypeSerializer().serialize(value)
                for index, value in enumerate(item.values())
            }
            update_expression = "SET " + ", ".join(
                f"#field{index} = :value{index}" for index in range(len(item))
            )
            condition = None
            if inventory_action == "create":
                names["#bus_key"] = "bus_id"
                condition = "attribute_not_exists(#bus_key)"
            elif inventory_action == "resize":
                names.update({"#capacity": "seat_capacity", "#available": "available_seats"})
                if expected_inventory == (None, None):
                    condition = (
                        "attribute_not_exists(#capacity) "
                        "AND attribute_not_exists(#available)"
                    )
                else:
                    old_capacity, old_available = expected_inventory
                    values[":old_capacity"] = TypeSerializer().serialize(
                        Decimal(str(old_capacity)) if isinstance(old_capacity, float) else old_capacity
                    )
                    values[":old_available"] = TypeSerializer().serialize(
                        Decimal(str(old_available)) if isinstance(old_available, float) else old_available
                    )
                    condition = (
                        "#capacity = :old_capacity AND #available = :old_available"
                    )
            request_options = {
                "TableName": TABLE_BUSES,
                "Key": {"bus_id": {"S": bus["bus_id"]}},
                "UpdateExpression": update_expression,
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": values,
            }
            if condition:
                request_options["ConditionExpression"] = condition
            self.dynamodb.meta.client.update_item(**request_options)
        else:
            with self.booking_lock:
                current = self.local_buses.get(bus["bus_id"])
                if inventory_action == "create" and current:
                    raise ValueError("That bus ID already exists.")
                if inventory_action == "resize":
                    if expected_inventory == (None, None):
                        if current and any(
                            key in current for key in inventory_fields
                        ):
                            raise ValueError("Seat inventory changed. Refresh and retry.")
                    elif not current or any(
                        current.get(field) != expected_inventory[index]
                        for index, field in enumerate(
                            ("seat_capacity", "available_seats")
                        )
                    ):
                        raise ValueError("Seat inventory changed. Refresh and retry.")
                updated = dict(bus)
                if current and inventory_action is None:
                    for field in inventory_fields:
                        if field in current:
                            updated[field] = current[field]
                        else:
                            updated.pop(field, None)
                self.local_buses[bus["bus_id"]] = updated

    def delete_bus(self, bus_id):
        if self.use_aws:
            self.buses.delete_item(
                Key={"bus_id": bus_id},
                ConditionExpression="attribute_exists(#bus_key) AND #available = #capacity",
                ExpressionAttributeNames={
                    "#bus_key": "bus_id",
                    "#available": "available_seats",
                    "#capacity": "seat_capacity",
                },
            )
            return
        with self.booking_lock:
            bus = self.local_buses.get(bus_id)
            if not bus:
                return
            if bus.get("available_seats") != bus.get("seat_capacity"):
                raise ValueError("Cancel active bookings before removing this bus.")
            del self.local_buses[bus_id]

    def list_routes(self):
        if not self.use_aws:
            return [dict(route) for route in self.local_routes.values()]
        items = []
        response = self.routes.scan()
        items.extend(response.get("Items", []))
        while "LastEvaluatedKey" in response:
            response = self.routes.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
            items.extend(response.get("Items", []))
        return items

    def get_route(self, route_id):
        if not self.use_aws:
            route = self.local_routes.get(route_id)
            return dict(route) if route else None
        return self.routes.get_item(Key={"route_id": route_id}).get("Item")

    def put_route(self, route):
        if self.use_aws:
            self.routes.put_item(Item=route)
        else:
            self.local_routes[route["route_id"]] = dict(route)

    def delete_route(self, route_id):
        if self.use_aws:
            self.routes.delete_item(Key={"route_id": route_id})
        else:
            self.local_routes.pop(route_id, None)

    @staticmethod
    def _ddb_item(item):
        serializer = TypeSerializer()
        return {key: serializer.serialize(value) for key, value in item.items()}

    def create_booking(self, booking):
        bus_id = booking["bus_id"]
        passenger_count = booking["passenger_count"]
        if self.use_aws:
            self.dynamodb.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": TABLE_BUSES,
                            "Key": {"bus_id": {"S": bus_id}},
                            "UpdateExpression": (
                                "SET available_seats = available_seats - :count"
                            ),
                            "ConditionExpression": (
                                "attribute_exists(bus_id) "
                                "AND attribute_exists(available_seats) "
                                "AND available_seats >= :count"
                            ),
                            "ExpressionAttributeValues": {
                                ":count": {"N": str(passenger_count)}
                            },
                        }
                    },
                    {
                        "Put": {
                            "TableName": TABLE_BOOKINGS,
                            "Item": self._ddb_item(booking),
                            "ConditionExpression": "attribute_not_exists(email)",
                        }
                    },
                ]
            )
            return
        with self.booking_lock:
            bus = self.local_buses.get(bus_id)
            if not bus or bus.get("available_seats", 0) < passenger_count:
                raise ValueError("Not enough seats are available on this bus.")
            key = (booking["email"], booking["booking_id"])
            if key in self.local_bookings:
                raise ValueError("Could not create a unique booking. Please retry.")
            bus["available_seats"] -= passenger_count
            self.local_bookings[key] = dict(booking)

    def list_bookings(self, email):
        if not self.use_aws:
            with self.booking_lock:
                return [
                    dict(booking)
                    for (booking_email, _), booking in self.local_bookings.items()
                    if booking_email == email
                ]
        items = []
        response = self.bookings.query(
            KeyConditionExpression=Key("email").eq(email)
        )
        items.extend(response.get("Items", []))
        while "LastEvaluatedKey" in response:
            response = self.bookings.query(
                KeyConditionExpression=Key("email").eq(email),
                ExclusiveStartKey=response["LastEvaluatedKey"],
            )
            items.extend(response.get("Items", []))
        return items

    def get_booking(self, email, booking_id):
        if not self.use_aws:
            with self.booking_lock:
                booking = self.local_bookings.get((email, booking_id))
                return dict(booking) if booking else None
        return self.bookings.get_item(
            Key={"email": email, "booking_id": booking_id}
        ).get("Item")

    def cancel_booking(self, email, booking_id):
        booking = self.get_booking(email, booking_id)
        if not booking:
            return None
        if booking.get("status") != "confirmed":
            raise ValueError("This booking has already been cancelled.")
        if self.use_aws:
            self.dynamodb.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": TABLE_BUSES,
                            "Key": {"bus_id": {"S": booking["bus_id"]}},
                            "UpdateExpression": (
                                "SET available_seats = available_seats + :count"
                            ),
                            "ConditionExpression": (
                                "attribute_exists(bus_id) "
                                "AND available_seats <= seat_capacity - :count"
                            ),
                            "ExpressionAttributeValues": {
                                ":count": {"N": str(booking["passenger_count"])}
                            },
                        }
                    },
                    {
                        "Update": {
                            "TableName": TABLE_BOOKINGS,
                            "Key": {
                                "email": {"S": email},
                                "booking_id": {"S": booking_id},
                            },
                            "UpdateExpression": "SET #status = :cancelled, cancelled_at = :now",
                            "ConditionExpression": "#status = :confirmed",
                            "ExpressionAttributeNames": {"#status": "status"},
                            "ExpressionAttributeValues": {
                                ":cancelled": {"S": "cancelled"},
                                ":confirmed": {"S": "confirmed"},
                                ":now": {"S": utc_now()},
                            },
                        }
                    },
                ]
            )
            booking["status"] = "cancelled"
            return booking
        with self.booking_lock:
            booking = self.local_bookings.get((email, booking_id))
            if not booking or booking["status"] != "confirmed":
                raise ValueError("This booking has already been cancelled.")
            bus = self.local_buses.get(booking["bus_id"])
            if not bus:
                raise ValueError("This bus is no longer available for cancellation.")
            available_seats = bus["available_seats"] + booking["passenger_count"]
            if available_seats > bus["seat_capacity"]:
                raise ValueError("Seat inventory is inconsistent; contact support.")
            bus["available_seats"] = available_seats
            booking["status"] = "cancelled"
            booking["cancelled_at"] = utc_now()
            return dict(booking)

    def add_history(self, bus):
        item = {
            "bus_id": bus["bus_id"],
            "recorded_at": bus["updated_at"],
            "latitude": bus["latitude"],
            "longitude": bus["longitude"],
            "speed_kmh": bus["speed_kmh"],
            "nearest_stop_id": bus.get("nearest_stop_id", ""),
        }
        if self.use_aws:
            for key in ("latitude", "longitude", "speed_kmh"):
                item[key] = Decimal(str(item[key]))
            self.history.put_item(Item=item)
        else:
            self.local_history.append(item)

    def get_subscription(self, stop_id, email):
        if self.use_aws:
            return self.subscriptions.get_item(
                Key={"stop_id": stop_id, "email": email}
            ).get("Item")
        return self.local_subscriptions.get((stop_id, email))

    def put_subscription(self, item):
        if self.use_aws:
            self.subscriptions.put_item(Item=item)
        else:
            self.local_subscriptions[(item["stop_id"], item["email"])] = item

    def set_preference(self, stop_id, email, favorite, alert_radius_km):
        item = self.get_subscription(stop_id, email) or {
            "stop_id": stop_id,
            "email": email,
            "is_subscribed": False,
        }
        item["favorite"] = favorite
        item["alert_radius_km"] = Decimal(str(alert_radius_km)) if self.use_aws else alert_radius_km
        if not favorite and not item.get("is_subscribed", False):
            self.delete_preference(stop_id, email)
        else:
            self.put_subscription(item)

    def delete_preference(self, stop_id, email):
        if self.use_aws:
            self.subscriptions.delete_item(Key={"stop_id": stop_id, "email": email})
        else:
            self.local_subscriptions.pop((stop_id, email), None)

    def unsubscribe(self, stop_id, email):
        item = self.get_subscription(stop_id, email)
        if not item:
            return
        if self.use_aws:
            subscription_arn = item.get("sns_subscription_arn", "")
            if subscription_arn.startswith("arn:"):
                self.sns.unsubscribe(SubscriptionArn=subscription_arn)
        item["is_subscribed"] = False
        if item.get("favorite"):
            self.put_subscription(item)
        else:
            self.delete_preference(stop_id, email)

    def subscriptions_for_stop(self, stop_id):
        if self.use_aws:
            return self.subscriptions.query(
                KeyConditionExpression=Key("stop_id").eq(stop_id)
            ).get("Items", [])
        return [
            item for (sub_stop, _), item in self.local_subscriptions.items()
            if sub_stop == stop_id
        ]

    def user_alert_topic(self, stop_id, email):
        if not self.use_aws:
            return None
        preference_key = f"{stop_id}\0{email}".encode("utf-8")
        suffix = hashlib.sha256(preference_key).hexdigest()[:32]
        response = self.sns.create_topic(Name=f"wayfinder-alert-{suffix}")
        return response["TopicArn"]

    def subscribe(self, stop, email, alert_radius_km):
        existing = self.get_subscription(stop["stop_id"], email)
        was_subscribed = bool(
            existing
            and existing.get("is_subscribed", bool(existing.get("sns_subscription_arn")))
        )
        item = existing or {
            "stop_id": stop["stop_id"],
            "email": email,
            "favorite": False,
        }
        item["alert_radius_km"] = Decimal(str(alert_radius_km)) if self.use_aws else alert_radius_km
        item["is_subscribed"] = True
        if self.use_aws:
            topic_arn = item.get("alert_topic_arn")
            needs_subscription = not was_subscribed or not topic_arn
            if not topic_arn:
                topic_arn = self.user_alert_topic(stop["stop_id"], email)
                item["alert_topic_arn"] = topic_arn
            if needs_subscription:
                response = self.sns.subscribe(
                    TopicArn=topic_arn,
                    Protocol="email",
                    Endpoint=email,
                    ReturnSubscriptionArn=True,
                )
                item["sns_subscription_arn"] = response.get(
                    "SubscriptionArn", "pending confirmation"
                )
        self.put_subscription(item)

    def publish_alert(self, stop, bus, subscription):
        if not self.use_aws:
            return
        if not subscription.get("is_subscribed", True):
            return
        topic_arn = subscription.get("alert_topic_arn")
        if not topic_arn:
            return
        distance = bus["distance_to_stop_km"]
        minutes = bus["eta_minutes"]
        self.sns.publish(
            TopicArn=topic_arn,
            Subject=f"Bus {bus['bus_id']} is near {stop['name']}",
            Message=(
                f"Bus {bus['bus_id']} on route {bus['route_id']} is about "
                f"{distance:.1f} km from {stop['name']} (estimated {minutes} min). "
                "This alert was sent using your personal distance preference."
            ),
        )

    def add_report(self, report):
        if self.use_aws:
            item = dict(report)
            item["latitude"] = Decimal(str(item["latitude"]))
            item["longitude"] = Decimal(str(item["longitude"]))
            self.reports.put_item(Item=item)
        else:
            self.local_reports.append(dict(report))

    def list_reports(self):
        if self.use_aws:
            items = []
            response = self.reports.scan()
            items.extend(response.get("Items", []))
            while "LastEvaluatedKey" in response:
                response = self.reports.scan(
                    ExclusiveStartKey=response["LastEvaluatedKey"]
                )
                items.extend(response.get("Items", []))
        else:
            items = list(self.local_reports)
        safe_items = [
            {
                "stop_id": item["stop_id"],
                "reported_at": item["reported_at"],
                "report_type": item["report_type"],
                "description": item["description"],
                "stop_name": item["stop_name"],
                "bus_id": item.get("bus_id", ""),
                "is_urgent": item.get("is_urgent", item["report_type"] in EMERGENCY_REPORT_TYPES),
                "latitude": float(item["latitude"]),
                "longitude": float(item["longitude"]),
            }
            for item in items
        ]
        return sorted(safe_items, key=lambda item: item["reported_at"], reverse=True)[:20]

def create_app():
    use_aws = os.getenv("USE_AWS", "false").lower() == "true"
    secret_key = os.getenv("FLASK_SECRET_KEY")
    api_key = os.getenv("GPS_API_KEY")
    trust_proxy = os.getenv("TRUST_PROXY", "false").lower() == "true"
    admin_emails = {
        email.strip().lower()
        for email in os.getenv("ADMIN_EMAILS", "").split(",")
        if email.strip()
    }
    driver_bus_assignments = {}
    for assignment in os.getenv("BUS_DRIVER_ASSIGNMENTS", "").split(","):
        if "=" not in assignment:
            continue
        email, bus_id = assignment.split("=", 1)
        if email.strip() and bus_id.strip():
            driver_bus_assignments[email.strip().lower()] = bus_id.strip()
    if (use_aws or trust_proxy) and (not secret_key or not api_key):
        raise RuntimeError(
            "Set FLASK_SECRET_KEY and GPS_API_KEY before enabling AWS or trusted-proxy mode."
        )
    cookie_secure = os.getenv("COOKIE_SECURE", "false").lower() == "true"
    if trust_proxy and not cookie_secure:
        raise RuntimeError("Set COOKIE_SECURE=true when TRUST_PROXY=true.")

    app = Flask(__name__)
    if trust_proxy:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1)
    app.config.update(
        SECRET_KEY=secret_key or secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=cookie_secure,
        PERMANENT_SESSION_LIFETIME=60 * 60 * 8,
        MAX_CONTENT_LENGTH=MAX_REQUEST_BYTES,
    )
    store = Store(use_aws)
    app.extensions["citybus_store"] = store
    app.extensions["citybus_api_key"] = api_key or "dev-gps-key-change-me"
    app.extensions["citybus_admin_emails"] = admin_emails
    app.extensions["citybus_driver_bus_assignments"] = driver_bus_assignments
    app.extensions["citybus_demo_gps_started_at"] = None

    def csrf_token():
        if "_csrf_token" not in session:
            session["_csrf_token"] = secrets.token_urlsafe(32)
        return session["_csrf_token"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    def csrf_protected(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            submitted = request.form.get("csrf_token", "")
            expected = session.get("_csrf_token", "")
            if not expected or not hmac.compare_digest(submitted, expected):
                flash("Your form expired. Please try again.", "error")
                return redirect(url_for("home"))
            return view(*args, **kwargs)
        return wrapped

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if "email" not in session:
                flash("Please sign in first.", "error")
                return redirect(url_for("home"))
            return view(*args, **kwargs)
        return wrapped

    def api_login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if "email" not in session:
                return jsonify({"error": "Sign in to use this endpoint."}), 401
            return view(*args, **kwargs)
        return wrapped

    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            email = session.get("email")
            if not email:
                return jsonify({"error": "Sign in to use this endpoint."}), 401
            if email.lower() not in admin_emails:
                return jsonify({"error": "Operator access is not authorized."}), 403
            return view(*args, **kwargs)
        return wrapped

    def api_csrf_protected(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not has_valid_api_csrf():
                return jsonify({"error": "Invalid or expired CSRF token."}), 400
            return view(*args, **kwargs)
        return wrapped

    def has_valid_api_csrf():
        submitted = request.headers.get("X-CSRF-Token", "")
        expected = session.get("_csrf_token", "")
        return bool(submitted and expected) and hmac.compare_digest(submitted, expected)

    def process_gps_update(
        payload,
        seat_capacity=None,
        available_seats=None,
        inventory_action=None,
        expected_inventory=None,
    ):
        required = ("bus_id", "latitude", "longitude")
        if not isinstance(payload, dict) or any(key not in payload for key in required):
            raise ValueError("Provide bus_id, latitude, and longitude.")
        bus_id = str(payload["bus_id"]).strip()
        if not bus_id or len(bus_id) > 64:
            raise ValueError("bus_id must be between 1 and 64 characters.")
        try:
            latitude = float(payload["latitude"])
            longitude = float(payload["longitude"])
            speed = float(payload.get("speed_kmh", 20))
        except (TypeError, ValueError):
            raise ValueError("Latitude, longitude, and speed must be numbers.") from None
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ValueError("Latitude or longitude is out of range.")
        if not (0 <= speed <= 160):
            raise ValueError("speed_kmh must be between 0 and 160.")

        stops = store.list_stops()
        if not stops:
            raise ValueError("No stops are configured. Add stops to the stops table first.")
        closest = min(
            stops,
            key=lambda stop: distance_km(
                latitude, longitude, float(stop["latitude"]), float(stop["longitude"])
            ),
        )
        distance = distance_km(
            latitude, longitude, float(closest["latitude"]), float(closest["longitude"])
        )
        effective_speed = max(speed, 5)
        previous = store.get_bus(bus_id) or {}
        route_id = str(payload.get("route_id") or previous.get("route_id") or "Unassigned")[:64]
        route = store.get_route(route_id)
        supplied_sequence = payload.get("stop_sequence")
        if route:
            stop_sequence = route.get("stop_sequence", [])
            if supplied_sequence is not None and supplied_sequence != stop_sequence:
                raise ValueError("stop_sequence must match the configured route.")
        else:
            stop_sequence = supplied_sequence if supplied_sequence is not None else previous.get("stop_sequence", [])
        if not isinstance(stop_sequence, list) or len(stop_sequence) > 100:
            raise ValueError("stop_sequence must be a list of at most 100 stop IDs.")
        stop_ids = {stop["stop_id"] for stop in stops}
        if any(not isinstance(stop_id, str) or stop_id not in stop_ids for stop_id in stop_sequence):
            raise ValueError("stop_sequence contains an unknown stop ID.")
        bus = {
            "bus_id": bus_id,
            "route_id": route_id,
            "latitude": latitude,
            "longitude": longitude,
            "speed_kmh": speed,
            "nearest_stop_id": closest["stop_id"],
            "nearest_stop_name": closest["name"],
            "distance_to_stop_km": round(distance, 2),
            "eta_minutes": max(1, round(distance / effective_speed * 60)),
            "updated_at": utc_now(),
            "stop_sequence": stop_sequence,
        }
        if seat_capacity is not None:
            bus["seat_capacity"] = seat_capacity
            bus["available_seats"] = available_seats
        else:
            for key in ("seat_capacity", "available_seats"):
                if key in previous:
                    bus[key] = int(previous[key])
        store.update_bus(
            bus,
            inventory_action=inventory_action,
            expected_inventory=expected_inventory,
        )
        store.add_history(bus)

        previous_latitude = previous.get("latitude")
        previous_longitude = previous.get("longitude")
        for stop in stops:
            subscriptions = store.subscriptions_for_stop(stop["stop_id"])
            if not subscriptions:
                continue
            stop_distance = distance_km(
                latitude, longitude, float(stop["latitude"]), float(stop["longitude"])
            )
            previous_distance = (
                distance_km(
                    float(previous_latitude),
                    float(previous_longitude),
                    float(stop["latitude"]),
                    float(stop["longitude"]),
                )
                if previous_latitude is not None and previous_longitude is not None
                else math.inf
            )
            for subscription in subscriptions:
                if not subscription.get("is_subscribed", True):
                    continue
                radius = float(subscription.get("alert_radius_km", ALERT_RADIUS_KM))
                if previous_distance > radius >= stop_distance:
                    alert_bus = {
                        **bus,
                        "distance_to_stop_km": round(stop_distance, 2),
                        "eta_minutes": max(1, round(stop_distance / effective_speed * 60)),
                    }
                    store.publish_alert(stop, alert_bus, subscription)
        return bus

    if not use_aws:
        for demo_bus in DEMO_BUSES:
            process_gps_update(demo_bus)

    @app.get("/")
    def home():
        try:
            stops = store.list_stops()
            buses = store.list_buses()
            preferences = {}
            reports = store.list_reports()
            home_stop_id = ""
            if session.get("email"):
                user = store.get_user(session["email"]) or {}
                home_stop_id = user.get("home_stop_id", "")
                for stop in stops:
                    preference = store.get_subscription(stop["stop_id"], session["email"])
                    if preference:
                        preferences[stop["stop_id"]] = {
                            **preference,
                            "alert_radius_km": float(
                                preference.get("alert_radius_km", ALERT_RADIUS_KM)
                            ),
                            "is_subscribed": preference.get("is_subscribed", True),
                            "favorite": preference.get("favorite", False),
                        }
        except (BotoCoreError, ClientError) as error:
            app.logger.exception("Unable to load dashboard data")
            flash(f"AWS data is temporarily unavailable: {error}", "error")
            stops, buses, preferences, reports, home_stop_id = [], [], {}, [], ""
        return render_template(
            "index.html",
            stops=stops,
            buses=buses,
            preferences=preferences,
            reports=reports,
            home_stop_id=home_stop_id,
            user_email=session.get("email"),
            driver_bus_id=driver_bus_assignments.get(
                (session.get("email") or "").lower(), ""
            ),
            demo_mode=not use_aws,
        )

    @app.get("/login")
    def login_page():
        if "email" in session:
            return redirect(url_for("home"))
        return render_template("login.html")

    @app.get("/register")
    def register_page():
        if "email" in session:
            return redirect(url_for("home"))
        return render_template("register.html")

    @app.get("/media/journey")
    def journey_image():
        return send_file(
            JOURNEY_IMAGE,
            mimetype="image/jpeg",
            conditional=True,
            max_age=86400,
        )

    @app.post("/register")
    @csrf_protected
    def register():
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        if len(email) > 254 or "@" not in email or len(email.rsplit("@", 1)[-1]) < 3:
            flash("Enter a valid email address.", "error")
            return redirect(url_for("register_page"))
        if len(password) < 12:
            flash("Use a password with at least 12 characters.", "error")
            return redirect(url_for("register_page"))
        if confirm_password and confirm_password != password:
            flash("The passwords do not match. Please try again.", "error")
            return redirect(url_for("register_page"))
        try:
            store.put_user({
                "email": email,
                "password_hash": generate_password_hash(password, method="pbkdf2:sha256:600000"),
                "created_at": utc_now(),
            })
        except ValueError:
            flash("An account with this email already exists. Please sign in.", "error")
            return redirect(url_for("register_page"))
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                flash("An account with this email already exists. Please sign in.", "error")
                return redirect(url_for("register_page"))
            app.logger.exception("Could not create account in DynamoDB")
            flash("Account creation is temporarily unavailable. Please try again shortly.", "error")
            return redirect(url_for("register_page"))
        except BotoCoreError:
            app.logger.exception("Could not create account in DynamoDB")
            flash("Account creation is temporarily unavailable. Please try again shortly.", "error")
            return redirect(url_for("register_page"))
        session.clear()
        session.permanent = True
        session["email"] = email
        flash("Your account is ready.", "success")
        return redirect(url_for("home"))

    @app.post("/login")
    @csrf_protected
    def login():
        email = request.form.get("email", "").strip().lower()
        user = store.get_user(email)
        if not user or not check_password_hash(user["password_hash"], request.form.get("password", "")):
            flash("Email or password is incorrect.", "error")
            return redirect(url_for("login_page"))
        session.clear()
        session.permanent = True
        session["email"] = email
        flash("Welcome back.", "success")
        return redirect(url_for("home"))

    @app.post("/location")
    @login_required
    @csrf_protected
    def set_location():
        stop_id = request.form.get("stop_id", "")
        try:
            stop = next((item for item in store.list_stops() if item["stop_id"] == stop_id), None)
            if not stop:
                flash("Choose a valid stop for your home location.", "error")
            else:
                store.set_home_stop(session["email"], stop_id)
                flash(f"{stop['name']} is now your home location.", "success")
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not save home location")
            flash("Could not save your location. Please try again.", "error")
        return redirect(url_for("home"))

    @app.post("/logout")
    @login_required
    @csrf_protected
    def logout():
        session.clear()
        flash("You have signed out.", "success")
        return redirect(url_for("home"))

    @app.post("/subscribe")
    @login_required
    @csrf_protected
    def subscribe():
        stop_id = request.form.get("stop_id", "")
        try:
            alert_radius = float(request.form.get("alert_radius_km", ALERT_RADIUS_KM))
        except ValueError:
            alert_radius = -1
        if alert_radius not in ALERT_RADII_KM:
            flash("Choose an alert distance of 0.5, 1, or 2 km.", "error")
            return redirect(url_for("home"))
        try:
            stop = next((item for item in store.list_stops() if item["stop_id"] == stop_id), None)
            if not stop:
                flash("Choose a valid stop.", "error")
            else:
                store.subscribe(stop, session["email"], alert_radius)
                if use_aws:
                    flash("Personal alert saved. Confirm the email from Amazon SNS to receive messages.", "success")
                else:
                    flash(f"Alert saved for {stop['name']} within {alert_radius:g} km in this demo.", "success")
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not create stop subscription")
            flash("Could not create the alert subscription. Check AWS permissions and table setup.", "error")
        return redirect(url_for("home"))

    @app.post("/favorite")
    @login_required
    @csrf_protected
    def favorite():
        stop_id = request.form.get("stop_id", "")
        favorite_value = request.form.get("favorite") == "true"
        try:
            stop = next((item for item in store.list_stops() if item["stop_id"] == stop_id), None)
            if not stop:
                flash("Choose a valid stop.", "error")
            else:
                existing = store.get_subscription(stop_id, session["email"]) or {}
                radius = float(existing.get("alert_radius_km", ALERT_RADIUS_KM))
                store.set_preference(stop_id, session["email"], favorite_value, radius)
                flash(
                    f"{stop['name']} {'added to' if favorite_value else 'removed from'} your favorites.",
                    "success",
                )
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not save stop favorite")
            flash("Could not save that favorite. Please try again.", "error")
        return redirect(url_for("home"))

    @app.post("/unsubscribe")
    @login_required
    @csrf_protected
    def unsubscribe():
        stop_id = request.form.get("stop_id", "")
        try:
            store.unsubscribe(stop_id, session["email"])
            flash("Stop alert subscription removed.", "success")
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not remove stop subscription")
            flash("Could not remove the alert subscription. Please try again.", "error")
        return redirect(url_for("home"))

    @app.post("/report")
    @login_required
    @csrf_protected
    def report():
        stop_id = request.form.get("stop_id", "")
        report_type = request.form.get("report_type", "")
        description = request.form.get("description", "").strip()
        bus_id = request.form.get("bus_id", "").strip()
        is_urgent = report_type in EMERGENCY_REPORT_TYPES
        try:
            stop = next((item for item in store.list_stops() if item["stop_id"] == stop_id), None)
            if not stop or report_type not in REPORT_TYPES:
                flash("Choose a valid stop and report type.", "error")
            elif is_urgent and not bus_id:
                flash("Enter the vehicle number for an urgent bus-condition report.", "error")
            elif len(bus_id) > 64:
                flash("Vehicle numbers must be 64 characters or fewer.", "error")
            elif not description or len(description) > 280:
                flash("Add a short report of up to 280 characters.", "error")
            else:
                report_item = {
                    "stop_id": stop_id,
                    "reported_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
                    "report_type": report_type,
                    "description": description,
                    "bus_id": bus_id,
                    "is_urgent": is_urgent,
                    "stop_name": stop["name"],
                    "latitude": float(stop["latitude"]),
                    "longitude": float(stop["longitude"]),
                    "reporter_email": session["email"],
                }
                store.add_report(report_item)
                if is_urgent:
                    flash(
                        "Urgent condition shared in the app. It is not verified and does not contact emergency services; call local emergency services directly if someone is in immediate danger.",
                        "success",
                    )
                else:
                    flash("Thanks — your commuter report was shared.", "success")
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not save commuter report")
            flash("Could not save your report. Please try again.", "error")
        return redirect(url_for("home"))

    @app.get("/api/buses")
    def api_buses():
        try:
            routes = {route["route_id"]: route for route in store.list_routes()}
            buses = store.list_buses()
            for bus in buses:
                route = routes.get(bus.get("route_id"))
                if route:
                    bus["stop_sequence"] = route["stop_sequence"]
            return jsonify({"buses": buses, "updated_at": utc_now()})
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not load buses")
            return jsonify({"error": "Bus data is temporarily unavailable."}), 503

    @app.get("/api/trips")
    def api_trips():
        from_stop_id = request.args.get("from_stop_id", "").strip()
        to_stop_id = request.args.get("to_stop_id", "").strip()
        if not from_stop_id or not to_stop_id:
            return jsonify({"error": "Select both a From location and a To location."}), 400
        if from_stop_id == to_stop_id:
            return jsonify({"error": "From and To locations must be different."}), 400
        try:
            stops = store.list_stops()
            stop_by_id = {stop["stop_id"]: stop for stop in stops}
            origin = stop_by_id.get(from_stop_id)
            destination = stop_by_id.get(to_stop_id)
            if not origin or not destination:
                return jsonify({"error": "Select valid locations from the dropdowns."}), 400

            results = []
            routes = {route["route_id"]: route for route in store.list_routes()}
            for bus in store.list_buses():
                route = routes.get(bus.get("route_id", ""))
                sequence = (
                    route.get("stop_sequence", [])
                    if route
                    else bus.get("stop_sequence", [])
                )
                if not isinstance(sequence, list):
                    continue
                origin_index = sequence.index(from_stop_id) if from_stop_id in sequence else -1
                destination_index = sequence.index(to_stop_id) if to_stop_id in sequence else -1
                if origin_index < 0 or destination_index <= origin_index:
                    continue

                speed = max(float(bus.get("speed_kmh", 0)), 5)
                distance_to_origin = distance_km(
                    float(bus["latitude"]),
                    float(bus["longitude"]),
                    float(origin["latitude"]),
                    float(origin["longitude"]),
                )
                trip_distance = distance_km(
                    float(origin["latitude"]),
                    float(origin["longitude"]),
                    float(destination["latitude"]),
                    float(destination["longitude"]),
                )
                results.append({
                    "bus_id": bus["bus_id"],
                    "route_id": bus.get("route_id", "Unassigned"),
                    "speed_kmh": speed,
                    "nearest_stop_name": bus.get("nearest_stop_name", ""),
                    "eta_to_origin_minutes": max(1, round(distance_to_origin / speed * 60)),
                    "ride_estimate_minutes": max(1, round(trip_distance / speed * 60)),
                    "updated_at": bus.get("updated_at", ""),
                })

            results.sort(key=lambda result: result["eta_to_origin_minutes"])
            return jsonify({
                "from": {"stop_id": from_stop_id, "name": origin["name"]},
                "to": {"stop_id": to_stop_id, "name": destination["name"]},
                "buses": results,
            })
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not search buses between locations")
            return jsonify({"error": "Bus search is temporarily unavailable."}), 503

    @app.get("/api/reports")
    def api_reports():
        try:
            return jsonify({"reports": store.list_reports()})
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not load commuter reports")
            return jsonify({"error": "Commuter reports are temporarily unavailable."}), 503

    @app.get("/api/bookings")
    @api_login_required
    def api_bookings():
        try:
            return jsonify({"bookings": store.list_bookings(session["email"])})
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not load user bookings")
            return jsonify({"error": "Bookings are temporarily unavailable."}), 503

    @app.post("/api/bookings")
    @api_login_required
    @api_csrf_protected
    def create_booking():
        if not request.is_json:
            return jsonify({"error": "Content-Type must be application/json."}), 415
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Request body must be a JSON object."}), 400

        bus_id = payload.get("bus_id")
        from_stop_id = payload.get("from_stop_id")
        to_stop_id = payload.get("to_stop_id")
        passenger_name = payload.get("passenger_name")
        raw_count = payload.get("passenger_count")
        if (
            not isinstance(bus_id, str)
            or not bus_id.strip()
            or len(bus_id.strip()) > 64
            or not isinstance(from_stop_id, str)
            or not isinstance(to_stop_id, str)
            or not isinstance(passenger_name, str)
            or not passenger_name.strip()
            or len(passenger_name.strip()) > 100
            or isinstance(raw_count, bool)
            or not isinstance(raw_count, (int, str))
        ):
            return jsonify({"error": "Provide a bus, two stops, passenger name, and passenger count."}), 400
        try:
            passenger_count = int(raw_count)
        except ValueError:
            return jsonify({"error": "Passenger count must be a whole number from 1 to 10."}), 400
        if passenger_count < 1 or passenger_count > 10:
            return jsonify({"error": "Passenger count must be a whole number from 1 to 10."}), 400
        if from_stop_id == to_stop_id:
            return jsonify({"error": "From and To locations must be different."}), 400

        try:
            stops = {stop["stop_id"]: stop for stop in store.list_stops()}
            origin = stops.get(from_stop_id)
            destination = stops.get(to_stop_id)
            if not origin or not destination:
                return jsonify({"error": "Choose valid configured From and To stops."}), 400
            bus = store.get_bus(bus_id.strip())
            if not bus:
                return jsonify({"error": "The selected bus was not found."}), 404
            route = store.get_route(bus.get("route_id", ""))
            sequence = (
                route.get("stop_sequence", [])
                if route
                else bus.get("stop_sequence", [])
            )
            if (
                not isinstance(sequence, list)
                or from_stop_id not in sequence
                or to_stop_id not in sequence
                or sequence.index(to_stop_id) <= sequence.index(from_stop_id)
            ):
                return jsonify({"error": "This bus does not serve the selected trip in that direction."}), 409
            if "available_seats" not in bus or "seat_capacity" not in bus:
                return jsonify({"error": "Seat inventory is not configured for this bus."}), 409
            if int(bus["available_seats"]) < passenger_count:
                return jsonify({"error": "Not enough seats are available on this bus."}), 409

            booking = {
                "email": session["email"],
                "booking_id": f"WB-{secrets.token_urlsafe(9)}",
                "bus_id": bus["bus_id"],
                "route_id": bus.get("route_id", "Unassigned"),
                "from_stop_id": from_stop_id,
                "from_stop_name": origin["name"],
                "to_stop_id": to_stop_id,
                "to_stop_name": destination["name"],
                "passenger_name": passenger_name.strip(),
                "passenger_count": passenger_count,
                "status": "confirmed",
                "created_at": utc_now(),
            }
            store.create_booking(booking)
            return jsonify({"booking": booking}), 201
        except ValueError as error:
            return jsonify({"error": str(error)}), 409
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                return jsonify({"error": "Seat inventory changed. Refresh availability and retry."}), 409
            app.logger.exception("Could not create booking")
            return jsonify({"error": "Booking is temporarily unavailable."}), 503
        except BotoCoreError:
            app.logger.exception("Could not create booking")
            return jsonify({"error": "Booking is temporarily unavailable."}), 503

    @app.delete("/api/bookings/<booking_id>")
    @api_login_required
    @api_csrf_protected
    def cancel_booking(booking_id):
        try:
            booking = store.cancel_booking(session["email"], booking_id)
            if not booking:
                return jsonify({"error": "Booking not found."}), 404
            return jsonify({"booking": booking})
        except ValueError as error:
            return jsonify({"error": str(error)}), 409
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                return jsonify({"error": "Booking changed while it was being cancelled. Refresh and retry."}), 409
            app.logger.exception("Could not cancel booking")
            return jsonify({"error": "Booking cancellation is temporarily unavailable."}), 503
        except BotoCoreError:
            app.logger.exception("Could not cancel booking")
            return jsonify({"error": "Booking cancellation is temporarily unavailable."}), 503

    def json_admin_payload():
        if not request.is_json:
            return None, (jsonify({"error": "Content-Type must be application/json."}), 415)
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return None, (jsonify({"error": "Request body must be a JSON object."}), 400)
        return payload, None

    def valid_identifier(value):
        return (
            isinstance(value, str)
            and value.isascii()
            and 1 <= len(value) <= 64
            and all(char.isalnum() or char in "-_" for char in value)
        )

    def parse_stop_payload(stop_id, payload, existing=None):
        existing = existing or {}
        name = payload.get("name", existing.get("name", ""))
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
            raise ValueError("Stop name must be between 1 and 120 characters.")
        values = {}
        for field, minimum, maximum in (
            ("latitude", -90, 90),
            ("longitude", -180, 180),
        ):
            try:
                raw_value = payload[field] if field in payload else existing[field]
                value = float(raw_value)
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"{field} must be a number.") from None
            if not math.isfinite(value) or not minimum <= value <= maximum:
                raise ValueError(f"{field} is out of range.")
            values[field] = value
        return {
            "stop_id": stop_id,
            "name": name.strip(),
            **values,
        }

    def parse_route_payload(route_id, payload, existing=None):
        existing = existing or {}
        name = payload.get("name", existing.get("name", route_id))
        sequence = payload.get("stop_sequence", existing.get("stop_sequence"))
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
            raise ValueError("Route name must be between 1 and 120 characters.")
        if (
            not isinstance(sequence, list)
            or len(sequence) < 2
            or len(sequence) > 100
            or any(not isinstance(stop_id, str) for stop_id in sequence)
            or len(sequence) != len(set(sequence))
        ):
            raise ValueError("stop_sequence must contain 2–100 unique configured stop IDs.")
        configured_stop_ids = {stop["stop_id"] for stop in store.list_stops()}
        if any(stop_id not in configured_stop_ids for stop_id in sequence):
            raise ValueError("stop_sequence contains an unknown stop ID.")
        return {
            "route_id": route_id,
            "name": name.strip(),
            "stop_sequence": sequence,
        }

    @app.get("/api/admin/stops")
    @admin_required
    def admin_list_stops():
        try:
            return jsonify({"stops": store.list_stops()})
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not list stops for operator")
            return jsonify({"error": "Stop data is temporarily unavailable."}), 503

    @app.post("/api/admin/stops")
    @admin_required
    @api_csrf_protected
    def admin_create_stop():
        payload, error = json_admin_payload()
        if error:
            return error
        stop_id = payload.get("stop_id")
        if not valid_identifier(stop_id):
            return jsonify({"error": "stop_id must be 1–64 letters, digits, hyphens, or underscores."}), 400
        try:
            if store.get_stop(stop_id):
                return jsonify({"error": "That stop ID already exists."}), 409
            stop = parse_stop_payload(stop_id, payload)
            store.put_stop(stop)
            return jsonify({"stop": stop}), 201
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not create stop")
            return jsonify({"error": "Stop could not be saved."}), 503

    @app.route("/api/admin/stops/<stop_id>", methods=["GET", "PUT", "DELETE"])
    @admin_required
    def admin_stop(stop_id):
        try:
            stop = store.get_stop(stop_id)
            if not stop:
                return jsonify({"error": "Stop not found."}), 404
            if request.method == "GET":
                return jsonify({"stop": stop})
            if request.method == "DELETE":
                if not has_valid_api_csrf():
                    return jsonify({"error": "Invalid or expired CSRF token."}), 400
                referenced = any(
                    stop_id in route.get("stop_sequence", [])
                    for route in store.list_routes()
                ) or any(
                    stop_id in bus.get("stop_sequence", [])
                    for bus in store.list_buses()
                )
                if referenced:
                    return jsonify({"error": "Remove this stop from all routes before deleting it."}), 409
                store.delete_stop(stop_id)
                return jsonify({"deleted": stop_id})
            if not has_valid_api_csrf():
                return jsonify({"error": "Invalid or expired CSRF token."}), 400
            payload, error = json_admin_payload()
            if error:
                return error
            updated = parse_stop_payload(stop_id, payload, stop)
            store.put_stop(updated)
            return jsonify({"stop": updated})
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not update stop")
            return jsonify({"error": "Stop operation is temporarily unavailable."}), 503

    @app.get("/api/admin/routes")
    @admin_required
    def admin_list_routes():
        try:
            return jsonify({"routes": store.list_routes()})
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not list routes")
            return jsonify({"error": "Route data is temporarily unavailable."}), 503

    @app.post("/api/admin/routes")
    @admin_required
    @api_csrf_protected
    def admin_create_route():
        payload, error = json_admin_payload()
        if error:
            return error
        route_id = payload.get("route_id")
        if not valid_identifier(route_id):
            return jsonify({"error": "route_id must be 1–64 letters, digits, hyphens, or underscores."}), 400
        try:
            if store.get_route(route_id):
                return jsonify({"error": "That route ID already exists."}), 409
            route = parse_route_payload(route_id, payload)
            store.put_route(route)
            return jsonify({"route": route}), 201
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not create route")
            return jsonify({"error": "Route could not be saved."}), 503

    @app.route("/api/admin/routes/<route_id>", methods=["GET", "PUT", "DELETE"])
    @admin_required
    def admin_route(route_id):
        try:
            route = store.get_route(route_id)
            if not route:
                return jsonify({"error": "Route not found."}), 404
            if request.method == "GET":
                return jsonify({"route": route})
            if not has_valid_api_csrf():
                return jsonify({"error": "Invalid or expired CSRF token."}), 400
            if request.method == "DELETE":
                if any(bus.get("route_id") == route_id for bus in store.list_buses()):
                    return jsonify({"error": "Reassign buses before deleting this route."}), 409
                store.delete_route(route_id)
                return jsonify({"deleted": route_id})
            payload, error = json_admin_payload()
            if error:
                return error
            updated = parse_route_payload(route_id, payload, route)
            store.put_route(updated)
            return jsonify({"route": updated})
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not update route")
            return jsonify({"error": "Route operation is temporarily unavailable."}), 503

    @app.get("/api/admin/buses")
    @admin_required
    def admin_list_buses():
        try:
            return jsonify({"buses": store.list_buses()})
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not list buses")
            return jsonify({"error": "Bus data is temporarily unavailable."}), 503

    @app.post("/api/admin/buses")
    @admin_required
    @api_csrf_protected
    def admin_create_bus():
        payload, error = json_admin_payload()
        if error:
            return error
        bus_id = payload.get("bus_id")
        route_id = payload.get("route_id")
        if not valid_identifier(bus_id) or not valid_identifier(route_id):
            return jsonify({"error": "Provide a valid bus_id and route_id."}), 400
        capacity = payload.get("seat_capacity")
        if isinstance(capacity, bool) or not isinstance(capacity, int) or not 1 <= capacity <= 500:
            return jsonify({"error": "seat_capacity must be a whole number from 1 to 500."}), 400
        try:
            if store.get_bus(bus_id):
                return jsonify({"error": "That bus ID already exists."}), 409
            route = store.get_route(route_id)
            if not route:
                return jsonify({"error": "Create the route before adding a bus."}), 400
            bus_payload = {
                **payload,
                "stop_sequence": route["stop_sequence"],
            }
            bus = process_gps_update(
                bus_payload,
                seat_capacity=capacity,
                available_seats=capacity,
                inventory_action="create",
            )
            return jsonify({"bus": bus}), 201
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return jsonify({"error": "That bus ID already exists."}), 409
            app.logger.exception("Could not create bus")
            return jsonify({"error": "Bus could not be saved."}), 503
        except BotoCoreError:
            app.logger.exception("Could not create bus")
            return jsonify({"error": "Bus could not be saved."}), 503

    @app.route("/api/admin/buses/<bus_id>", methods=["GET", "PUT", "DELETE"])
    @admin_required
    def admin_bus(bus_id):
        try:
            bus = store.get_bus(bus_id)
            if not bus:
                return jsonify({"error": "Bus not found."}), 404
            if request.method == "GET":
                return jsonify({"bus": bus})
            if not has_valid_api_csrf():
                return jsonify({"error": "Invalid or expired CSRF token."}), 400
            if request.method == "DELETE":
                store.delete_bus(bus_id)
                return jsonify({"deleted": bus_id})
            payload, error = json_admin_payload()
            if error:
                return error
            allowed = {"route_id", "latitude", "longitude", "speed_kmh", "seat_capacity"}
            if set(payload) - allowed:
                return jsonify({"error": "Only route_id, location, speed, and seat_capacity may be updated."}), 400
            route_id = payload.get("route_id", bus.get("route_id", ""))
            route = store.get_route(route_id)
            if not route:
                return jsonify({"error": "Choose an existing route."}), 400
            has_inventory = (
                "seat_capacity" in bus and "available_seats" in bus
            )
            current_capacity = int(bus.get("seat_capacity", 0))
            current_available = int(bus.get("available_seats", current_capacity))
            reserved = current_capacity - current_available
            capacity = payload.get("seat_capacity")
            if capacity is not None:
                if isinstance(capacity, bool) or not isinstance(capacity, int) or not 1 <= capacity <= 500:
                    return jsonify({"error": "seat_capacity must be a whole number from 1 to 500."}), 400
                if capacity < reserved:
                    return jsonify({"error": "Capacity cannot be lower than the number of active reservations."}), 409
                available = capacity - reserved
            else:
                capacity = current_capacity if has_inventory else None
                available = current_available if has_inventory else None
            inventory_action = "resize" if "seat_capacity" in payload else None
            expected_inventory = (
                (current_capacity, current_available)
                if has_inventory
                else (None, None)
            )
            update_payload = {
                **bus,
                **payload,
                "bus_id": bus_id,
                "route_id": route_id,
                "stop_sequence": route["stop_sequence"],
            }
            updated = process_gps_update(
                update_payload,
                seat_capacity=capacity,
                available_seats=available,
                inventory_action=inventory_action,
                expected_inventory=expected_inventory if inventory_action else None,
            )
            return jsonify({"bus": updated})
        except ValueError as error:
            return jsonify({"error": str(error)}), 409
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                message = (
                    "Cancel active bookings before removing this bus."
                    if request.method == "DELETE"
                    else "Seat inventory changed. Refresh and retry."
                )
                return jsonify({"error": message}), 409
            app.logger.exception("Could not update bus")
            return jsonify({"error": "Bus operation is temporarily unavailable."}), 503
        except BotoCoreError:
            app.logger.exception("Could not update bus")
            return jsonify({"error": "Bus operation is temporarily unavailable."}), 503

    @app.post("/api/gps-update")
    def gps_update():
        supplied_key = request.headers.get("X-API-Key", "")
        api_key_valid = bool(supplied_key) and hmac.compare_digest(
            supplied_key, app.extensions["citybus_api_key"]
        )
        assigned_bus_id = ""
        if not api_key_valid:
            email = (session.get("email") or "").lower()
            if not email:
                return jsonify({"error": "Sign in as an assigned bus driver or provide a valid device API key."}), 401
            assigned_bus_id = driver_bus_assignments.get(email, "")
            if not assigned_bus_id:
                return jsonify({"error": "This account is not assigned to a bus for GPS reporting."}), 403
            if not has_valid_api_csrf():
                return jsonify({"error": "Invalid or expired CSRF token."}), 400
        if not request.is_json:
            return jsonify({"error": "Content-Type must be application/json."}), 415
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Request body must be a JSON object."}), 400
        try:
            if assigned_bus_id:
                requested_bus_id = payload.get("bus_id")
                if requested_bus_id and requested_bus_id != assigned_bus_id:
                    return jsonify({"error": "You can only report GPS for your assigned bus."}), 403
                if not store.get_bus(assigned_bus_id):
                    return jsonify({"error": "Your assigned bus is not configured."}), 409
                payload["bus_id"] = assigned_bus_id
            bus = process_gps_update(payload)
            return jsonify({"bus": bus}), 200
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not store GPS update")
            return jsonify({"error": "GPS update could not be stored."}), 503

    @app.post("/api/demo/gps-update")
    @api_login_required
    @api_csrf_protected
    def demo_gps_update():
        if use_aws:
            return jsonify({"error": "Demo GPS is disabled in AWS mode."}), 404
        now = time.monotonic()
        started_at = app.extensions["citybus_demo_gps_started_at"]
        if started_at is None:
            started_at = now
            app.extensions["citybus_demo_gps_started_at"] = started_at
        phase = (now - started_at) * (2 * math.pi / 480)
        demo_bus = DEMO_BUSES[0]
        update = {
            **demo_bus,
            "latitude": demo_bus["latitude"] + 0.005 * math.sin(phase),
            "longitude": demo_bus["longitude"] + 0.005 * math.cos(phase),
            "speed_kmh": 35,
        }
        try:
            bus = process_gps_update(update)
            return jsonify({"bus": bus, "simulated": True})
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not update demo GPS position")
            return jsonify({"error": "Demo GPS update failed."}), 503

    @app.post("/demo/update")
    @login_required
    @csrf_protected
    def demo_update():
        if use_aws:
            return jsonify({"error": "Demo updates are disabled in AWS mode."}), 404
        try:
            bus = next((bus for bus in store.list_buses() if bus["bus_id"] == "BUS-104"), DEMO_BUSES[0])
            update = {
                **bus,
                "latitude": bus["latitude"] + 0.001,
                "longitude": bus["longitude"] + 0.001,
            }
            result = process_gps_update(update)
            flash("Demo bus position updated.", "success")
        except (BotoCoreError, ClientError):
            app.logger.exception("Could not update demo bus")
            flash("Could not update the demo bus.", "error")
        return redirect(url_for("home"))

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=False)
