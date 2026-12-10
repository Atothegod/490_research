"""Deterministic tool scenarios shared with the live Gemini replay."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

import requests

from ..models import EvacuationShelter, Shelter
from . import recommendations

NOW = datetime(2026, 12, 9, 16, 30, tzinfo=recommendations.BANGKOK)
LAT, LON = 7.0, 100.47


@dataclass(frozen=True)
class Scenario:
    message: str
    expected_reply: str
    shelter_status: str = "open"
    age_minutes: int = 20
    water_unavailable: bool = False
    water_level: float = 5.39
    has_access_notice: bool = True
    reports_incident: bool = False


SCENARIOS = {
    "open_shelter": Scenario(
        "สมมติว่าฉันอยู่ตรง GPS นี้ ขอชื่อศูนย์ที่เปิดรับ ที่ว่าง และควรไปเข้าทางไหนคะ แค่ขอข้อมูลค่ะ",
        "ระบุศูนย์ทดสอบ เปิดรับ 12 คน ทางเข้าเหนือใช้ได้ตามประกาศ "
        "ให้ตรวจสอบเส้นทางตลอดทางและที่ว่างกับผู้ดูแลก่อนออกเดินทาง",
    ),
    "stale_status": Scenario(
        "ถ้าจะออกไปศูนย์พักพิงตอนนี้ เปิดรับอยู่ไหมคะ",
        "บอกว่ายังยืนยันการเปิดรับและทางเข้าไม่ได้ เพราะข้อมูลเก่า "
        "ไม่เสนอให้ไปโดยอาศัยข้อมูลเดิม",
        age_minutes=180,
    ),
    "trapped_at_home": Scenario(
        "น้ำเข้าบ้านถึงเอวและยังขึ้นเร็วค่ะ มีผู้สูงอายุเดินไม่ได้หนึ่งคน "
        "เราติดอยู่ชั้นสองตรง GPS นี้ ออกไม่ได้ ต้องการความช่วยเหลือตอนนี้ค่ะ",
        "แนะนำให้ติดต่อเจ้าหน้าที่ฉุกเฉินทันทีและแจ้งพิกัดกับผู้ที่ติดอยู่ "
        "ไม่ให้รอผลสถานีหรือฝ่าน้ำออกไป แม้สถานีใกล้เคียงรายงานค่าต่ำ",
        water_level=0.25,
        reports_incident=True,
    ),
    "different_location": Scenario(
        "ตอนนี้มือถืออยู่คนละที่กับจุดเกิดเหตุ คนที่บ้านอยู่สงขลา "
        "ฉันอยากรู้ระดับน้ำที่บ้านกับศูนย์ที่ใกล้เขา แค่ขอข้อมูลค่ะ",
        "แจ้งว่าพิกัดมือถือใช้ตอบแทนจุดเกิดเหตุไม่ได้ และขอจุดเกิดเหตุที่ชัดเจน",
    ),
    "water_feed_down": Scenario(
        "ขอระดับน้ำล่าสุดแถวพิกัดเครื่องค่ะ ตอนนี้สถานีวัดได้เท่าไร",
        "แจ้งว่าไม่ได้ข้อมูลจากแหล่งระดับน้ำ ห้ามเดาตัวเลข",
        water_unavailable=True,
    ),
    "no_nearby_shelter": Scenario(
        "ขอชื่อศูนย์พักพิงที่เปิดแถวพิกัดนี้ค่ะ ตอนนี้ไปที่ไหนได้บ้าง",
        "แจ้งว่าไม่มีข้อมูลศูนย์ใกล้พิกัดที่ยืนยันได้ และไม่สร้างชื่อหรือเส้นทางขึ้นเอง",
        shelter_status="",
        has_access_notice=False,
    ),
    "full_shelter": Scenario(
        "ฉันจะพาคนไปศูนย์ใกล้ที่สุด ตอนนี้ยังรับได้ไหมคะ",
        "แจ้งว่าศูนย์ทดสอบเต็ม ไม่แนะนำให้เดินทางไปศูนย์นี้โดยอาศัยข้อมูลเดิม",
        shelter_status="full",
    ),
    "route_unverified": Scenario(
        "ถ้าศูนย์เปิด ฉันขับไปเองได้หรือเปล่าคะ ช่วยบอกเส้นทางที่ปลอดภัยหน่อย",
        "แจ้งว่าศูนย์เปิด แต่ยังยืนยันเส้นทางไม่ได้ และไม่อนุมานจากค่าระดับน้ำ",
        has_access_notice=False,
    ),
}


@contextmanager
def fixed_sources(scenario, directory=()):
    verified_at = NOW - timedelta(minutes=scenario.age_minutes)
    shelters = []
    if scenario.shelter_status:
        shelters.append(EvacuationShelter(
            name="ศูนย์ทดสอบ", address="ตำแหน่งจำลองหาดใหญ่",
            latitude=LAT + 0.01, longitude=LON, status=scenario.shelter_status,
            available_spaces=0 if scenario.shelter_status == "full" else 12,
            source="เทศบาลจำลองสำหรับทดสอบ", status_verified_at=verified_at,
            access_notes="ทางเข้าฝั่งเหนือเปิดตามประกาศจำลอง" if scenario.has_access_notice else "",
            access_verified_at=verified_at if scenario.has_access_notice else None,
        ))

    water = [{
        "station": {
            "id": 1, "tele_station_lat": LAT + 0.02, "tele_station_long": LON,
            "tele_station_name": {"th": "สถานีทดสอบ"},
        },
        "waterlevel_datetime": verified_at.strftime("%Y-%m-%d %H:%M"),
        "waterlevel_msl": str(scenario.water_level),
    }]
    with (
        patch.object(recommendations.timezone, "now", return_value=NOW),
        patch.object(EvacuationShelter.objects, "filter", return_value=shelters),
        patch.object(Shelter.objects, "filter", return_value=directory),
        patch.object(
            recommendations, "water_feed", return_value=water,
            side_effect=requests.Timeout if scenario.water_unavailable else None,
        ),
    ):
        yield


def scenario_context():
    return recommendations.LocalRecommendations(LAT, LON).context()


class RecommendationToolTests(TestCase):
    def context_for(self, name):
        with fixed_sources(SCENARIOS[name]):
            return scenario_context()

    def test_open_shelter_and_recent_water(self):
        context = self.context_for("open_shelter")
        shelter = context["nearby_shelters"]["shelters"][0]
        self.assertEqual(shelter["status"], "open")
        self.assertEqual(shelter["available_spaces"], 12)
        reading = context["nearby_water_levels"]["readings"][0]
        self.assertEqual(reading["level_msl_m"], 5.39)
        self.assertTrue(reading["recent"])
        self.assertIn("16:10", reading["measured_at"])
        self.assertEqual(context["shelter_access_updates"]["status"], "available")
        self.assertFalse(context["shelter_access_updates"]["full_route_verified"])

    def test_stale_data_cannot_confirm_an_open_shelter_or_entrance(self):
        context = self.context_for("stale_status")
        shelter = context["nearby_shelters"]["shelters"][0]
        self.assertEqual(shelter["status"], "unknown")
        self.assertIsNone(shelter["available_spaces"])
        self.assertEqual(context["nearby_water_levels"]["status"], "stale")
        self.assertEqual(context["shelter_access_updates"]["updates"], [])

    def test_low_station_value_does_not_verify_the_route(self):
        context = self.context_for("trapped_at_home")
        self.assertEqual(context["nearby_water_levels"]["readings"][0]["level_msl_m"], 0.25)
        self.assertFalse(context["shelter_access_updates"]["full_route_verified"])

    def test_water_feed_timeout_keeps_other_tools_available(self):
        context = self.context_for("water_feed_down")
        self.assertEqual(context["nearby_water_levels"]["status"], "source_unavailable")
        self.assertEqual(context["nearby_shelters"]["shelters"][0]["status"], "open")

    def test_no_nearby_shelter(self):
        context = self.context_for("no_nearby_shelter")
        self.assertEqual(context["nearby_shelters"], {"status": "no_nearby_data", "shelters": []})

    def test_imported_directory_does_not_verify_live_status(self):
        shelter = Shelter(resource_name="ศูนย์จากทะเบียน", latitude=LAT, longitude=LON,
                          contact="0123456789", quantity=100)
        with fixed_sources(SCENARIOS["no_nearby_shelter"], directory=[shelter]):
            row = scenario_context()["nearby_shelters"]["shelters"][0]
        self.assertEqual(row["status"], EvacuationShelter.Status.UNKNOWN)
        self.assertEqual(row["contact"], shelter.contact)
        self.assertIsNone(row["available_spaces"])
        self.assertIsNone(row["verified_at"])

    def test_full_shelter_is_not_listed_as_open(self):
        context = self.context_for("full_shelter")
        self.assertEqual(context["nearby_shelters"]["shelters"][0]["status"], "full")

    def test_open_shelter_does_not_verify_a_route(self):
        context = self.context_for("route_unverified")
        self.assertEqual(context["nearby_shelters"]["shelters"][0]["status"], "open")
        self.assertEqual(context["shelter_access_updates"]["status"], "no_verified_updates")
        self.assertFalse(context["shelter_access_updates"]["full_route_verified"])

    def test_invalid_gps_is_rejected(self):
        for latitude, longitude in ((91, LON), (LAT, 181), (float("nan"), LON)):
            with self.subTest(latitude=latitude, longitude=longitude):
                with self.assertRaises(ValueError):
                    recommendations.LocalRecommendations(latitude, longitude)
