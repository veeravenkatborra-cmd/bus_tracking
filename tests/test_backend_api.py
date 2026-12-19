import os
import unittest
from unittest.mock import patch

from app import create_app


class BackendApiTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(
            os.environ,
            {
                "USE_AWS": "false",
                "ADMIN_EMAILS": "operator@example.com",
                "BUS_DRIVER_ASSIGNMENTS": (
                    "rider@example.com=BUS-104,operator@example.com=BUS-104"
                ),
                "FLASK_SECRET_KEY": "test-secret-key",
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()
        self.store = self.app.extensions["citybus_store"]

    def sign_in(self, email="rider@example.com"):
        with self.client.session_transaction() as state:
            state["email"] = email
            state["_csrf_token"] = "test-csrf-token"

    def csrf_headers(self):
        return {"X-CSRF-Token": "test-csrf-token"}

    def test_booking_reserves_and_restores_inventory(self):
        self.assertEqual(self.client.get("/api/bookings").status_code, 401)
        self.sign_in()
        payload = {
            "bus_id": "BUS-104",
            "from_stop_id": "STP-001",
            "to_stop_id": "STP-002",
            "passenger_name": "Test Rider",
            "passenger_count": 2,
        }

        response = self.client.post(
            "/api/bookings",
            json=payload,
            headers=self.csrf_headers(),
        )
        self.assertEqual(response.status_code, 201)
        booking = response.get_json()["booking"]
        self.assertEqual(
            self.store.get_bus("BUS-104")["available_seats"],
            38,
        )
        gps_update = self.client.post(
            "/api/gps-update",
            json={
                "bus_id": "BUS-104",
                "route_id": "KDP-HYD",
                "latitude": 15.5,
                "longitude": 78.14,
                "speed_kmh": 62,
                "stop_sequence": ["STP-001", "STP-002", "STP-003"],
            },
            headers={"X-API-Key": "dev-gps-key-change-me"},
        )
        self.assertEqual(gps_update.status_code, 200)
        self.assertEqual(
            self.store.get_bus("BUS-104")["available_seats"],
            38,
        )
        self.assertEqual(
            self.client.get("/api/bookings").get_json()["bookings"][0]["booking_id"],
            booking["booking_id"],
        )

        cancelled = self.client.delete(
            f"/api/bookings/{booking['booking_id']}",
            headers=self.csrf_headers(),
        )
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(
            self.store.get_bus("BUS-104")["available_seats"],
            40,
        )
        self.assertEqual(
            self.client.delete(
                f"/api/bookings/{booking['booking_id']}",
                headers=self.csrf_headers(),
            ).status_code,
            409,
        )

    def test_booking_rejects_wrong_direction_and_insufficient_inventory(self):
        self.sign_in()
        headers = self.csrf_headers()
        base_payload = {
            "bus_id": "BUS-104",
            "from_stop_id": "STP-003",
            "to_stop_id": "STP-001",
            "passenger_name": "Test Rider",
            "passenger_count": 1,
        }
        self.assertEqual(
            self.client.post("/api/bookings", json=base_payload, headers=headers).status_code,
            409,
        )

        full_bus_payload = {
            **base_payload,
            "from_stop_id": "STP-001",
            "to_stop_id": "STP-002",
            "passenger_count": 2,
        }
        self.store.local_buses["BUS-104"]["available_seats"] = 1
        self.assertEqual(
            self.client.post(
                "/api/bookings",
                json=full_bus_payload,
                headers=headers,
            ).status_code,
            409,
        )
        self.assertEqual(self.store.get_bus("BUS-104")["available_seats"], 1)

    def test_admin_routes_require_allowlist_and_csrf(self):
        self.assertEqual(self.client.get("/api/admin/stops").status_code, 401)
        self.sign_in()
        self.assertEqual(self.client.get("/api/admin/stops").status_code, 403)

        self.sign_in("operator@example.com")
        route_payload = {
            "route_id": "TEST-ROUTE",
            "name": "Test route",
            "stop_sequence": ["STP-001", "STP-002"],
        }
        self.assertEqual(
            self.client.post("/api/admin/routes", json=route_payload).status_code,
            400,
        )
        created_route = self.client.post(
            "/api/admin/routes",
            json=route_payload,
            headers=self.csrf_headers(),
        )
        self.assertEqual(created_route.status_code, 201)

        created_bus = self.client.post(
            "/api/admin/buses",
            json={
                "bus_id": "TEST-BUS",
                "route_id": "TEST-ROUTE",
                "latitude": 14.4673,
                "longitude": 78.8242,
                "speed_kmh": 20,
                "seat_capacity": 12,
            },
            headers=self.csrf_headers(),
        )
        self.assertEqual(created_bus.status_code, 201)
        self.assertEqual(
            self.client.get(
                "/api/trips?from_stop_id=STP-001&to_stop_id=STP-002"
            ).status_code,
            200,
        )
        self.assertIn(
            "TEST-BUS",
            [
                bus["bus_id"]
                for bus in self.client.get(
                    "/api/trips?from_stop_id=STP-001&to_stop_id=STP-002"
                ).get_json()["buses"]
            ],
        )
        self.assertEqual(
            self.client.post(
                "/api/bookings",
                json={
                    "bus_id": "TEST-BUS",
                    "from_stop_id": "STP-001",
                    "to_stop_id": "STP-002",
                    "passenger_name": "Test Rider",
                    "passenger_count": 2,
                },
                headers=self.csrf_headers(),
            ).status_code,
            201,
        )
        self.assertEqual(
            self.client.put(
                "/api/admin/buses/TEST-BUS",
                json={"seat_capacity": 1},
                headers=self.csrf_headers(),
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.put(
                "/api/admin/buses/TEST-BUS",
                json={"seat_capacity": 2},
                headers=self.csrf_headers(),
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.delete(
                "/api/admin/buses/TEST-BUS",
                headers=self.csrf_headers(),
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.delete(
                "/api/admin/routes/TEST-ROUTE",
                headers=self.csrf_headers(),
            ).status_code,
            409,
        )

    def test_admin_can_create_update_and_delete_unreferenced_stop(self):
        self.sign_in("operator@example.com")
        headers = self.csrf_headers()
        created = self.client.post(
            "/api/admin/stops",
            json={
                "stop_id": "TEST-STOP",
                "name": "Test stop",
                "latitude": 13.0,
                "longitude": 79.0,
            },
            headers=headers,
        )
        self.assertEqual(created.status_code, 201)
        updated = self.client.put(
            "/api/admin/stops/TEST-STOP",
            json={"name": "Updated test stop"},
            headers=headers,
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.get_json()["stop"]["name"], "Updated test stop")
        deleted = self.client.delete("/api/admin/stops/TEST-STOP", headers=headers)
        self.assertEqual(deleted.status_code, 200)

    def test_phone_gps_uses_assigned_bus_session_and_csrf(self):
        guest_page = self.client.get("/")
        self.assertNotIn(b"Start phone GPS", guest_page.data)
        payload = {
            "bus_id": "BUS-104",
            "latitude": 15.6,
            "longitude": 78.2,
            "speed_kmh": 36,
        }
        self.assertEqual(self.client.post("/api/gps-update", json=payload).status_code, 401)
        self.sign_in()
        driver_page = self.client.get("/")
        self.assertIn(b"Start phone GPS", driver_page.data)
        self.assertIn(b"Start demo GPS", driver_page.data)
        self.assertNotIn(b"GPS_API_KEY", driver_page.data)
        self.assertNotIn(b"X-API-Key", driver_page.data)
        self.assertEqual(self.client.post("/api/gps-update", json=payload).status_code, 400)
        spoofed = {**payload, "bus_id": "BUS-208"}
        self.assertEqual(
            self.client.post(
                "/api/gps-update",
                json=spoofed,
                headers=self.csrf_headers(),
            ).status_code,
            403,
        )
        accepted = self.client.post(
            "/api/gps-update",
            json=payload,
            headers=self.csrf_headers(),
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(
            accepted.get_json()["bus"]["latitude"],
            payload["latitude"],
        )

    def test_device_key_and_demo_gps_modes(self):
        payload = {
            "bus_id": "BUS-208",
            "latitude": 16.4,
            "longitude": 78.0,
            "speed_kmh": 35,
        }
        device_update = self.client.post(
            "/api/gps-update",
            json=payload,
            headers={"X-API-Key": "dev-gps-key-change-me"},
        )
        self.assertEqual(device_update.status_code, 200)

        self.assertEqual(
            self.client.post("/api/demo/gps-update").status_code,
            401,
        )
        self.sign_in()
        demo_update = self.client.post(
            "/api/demo/gps-update",
            json={},
            headers=self.csrf_headers(),
        )
        self.assertEqual(demo_update.status_code, 200)
        self.assertTrue(demo_update.get_json()["simulated"])


if __name__ == "__main__":
    unittest.main()
