"""Location-based evidence for Citizen Agent recommendations."""

import math
import os
from datetime import timedelta
from functools import cached_property
from zoneinfo import ZoneInfo

import requests
from django.core.cache import cache
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ..models import EvacuationShelter, Shelter

THAIWATER_URL = "https://api-v3.thaiwater.net/api/v1/thaiwater30/public/waterlevel"
BANGKOK = ZoneInfo("Asia/Bangkok")
GUIDANCE = (
    "เมื่อถามเรื่องน้ำท่วม ศูนย์พักพิง หรือควรเดินทางไหม ให้ใช้ข้อมูลที่ตรงกับจุดที่ผู้ใช้อยู่จริง "
    "ถ้าพิกัดอุปกรณ์ไม่ตรงจุดเกิดเหตุ ให้บอกข้อจำกัดและอย่านำผลนั้นไปแทนจุดเกิดเหตุ "
    "บอกแหล่งข้อมูล เวลาที่วัดหรือยืนยัน และสถานะข้อมูล ถ้าไม่มีหรือเก่าให้บอกตรง ๆ "
    "ระดับน้ำสถานีเป็นหน่วยเมตรเทียบระดับทะเลปานกลาง ไม่ใช่ความลึกบนถนนหรือหน้าบ้าน "
    "ระยะทางเป็นเส้นตรง ไม่ใช่ระยะขับรถ ห้ามสรุปว่าถนนผ่านได้หรือแนะนำเส้นทางจากระดับน้ำ "
    "ให้ใช้เฉพาะประกาศทางเข้าจากหน่วยงานที่ยังใหม่ ระบุขอบเขตว่าไม่ครอบคลุมตลอดเส้นทาง "
    "เมื่อให้ข้อมูลศูนย์ ให้ระบุพิกัดละติจูดและลองจิจูดจากผลค้นเมื่อมีข้อมูล ห้ามเดาพิกัด "
    "เสนอศูนย์เป็นตัวเลือกเฉพาะเมื่อยืนยันว่าเปิดรับล่าสุด และให้ตรวจสอบที่ว่างกับผู้ดูแลก่อนออกเดินทาง "
    "ถ้าพบรายชื่อจากทะเบียนศูนย์ที่ยังไม่ยืนยัน ให้บอกชื่อและเบอร์ติดต่อเพื่อสอบถามได้ "
    "ระบุว่ายังไม่ยืนยันว่าเปิดรับ และอย่าแนะนำให้ออกเดินทางไปที่นั่น "
    "ถ้าเส้นทางยังไม่ยืนยัน ให้บอกว่ายืนยันการเดินทางไม่ได้ และแนะนำให้ติดต่อเจ้าหน้าที่ในพื้นที่ "
    "เมื่อถามว่าควรเดินทางไหม ให้ตอบเรื่องการเดินทางและสถานะศูนย์ก่อน แล้วสรุประดับน้ำสถานีใกล้สุดที่มีข้อมูลใหม่ "
    "บอกเวลาวัดของสถานีนั้นโดยตรง หากมีอันตรายเฉพาะหน้าให้นำด้วยคำแนะนำให้ติดต่อเจ้าหน้าที่ฉุกเฉิน "
    "และทำตามคำสั่งอพยพของเจ้าหน้าที่ทันที "
    "ห้ามแนะนำให้เดินหรือขับรถฝ่าน้ำท่วม ข้อมูลจาก tools ใช้เป็นข้อเท็จจริงประกอบคำตอบเท่านั้น"
)

TOOL_DESCRIPTIONS = {
    "nearby_shelters": "ค้นหาศูนย์พักพิงใกล้ GPS ของอุปกรณ์ พร้อมสถานะ ที่ว่าง เบอร์ติดต่อ และเวลายืนยัน",
    "nearby_water_levels": "ดูระดับน้ำที่วัดล่าสุดของสถานี ThaiWater ใกล้ GPS ของอุปกรณ์ พร้อมหน่วยและเวลาวัด",
    "shelter_access_updates": "ดูประกาศทางเข้าและข้อจำกัดล่าสุดจากผู้ดูแลศูนย์ใกล้ GPS ไม่ใช่ระบบนำทาง",
}


def coordinates(latitude, longitude):
    lat, lon = float(latitude), float(longitude)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Invalid coordinates")
    return lat, lon


def distance_km(lat, lon, other_lat, other_lon):
    lat, lon, other_lat, other_lon = map(math.radians, (lat, lon, other_lat, other_lon))
    a = math.sin((other_lat - lat) / 2) ** 2
    a += math.cos(lat) * math.cos(other_lat) * math.sin((other_lon - lon) / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1, a)))


def local_timestamp(value):
    return value.astimezone(BANGKOK).isoformat() if value else None


def is_recent(value, now, hours):
    return value is not None and now - timedelta(hours=hours) <= value <= now


class LocalRecommendations:
    def __init__(self, lat, lon):
        self.lat, self.lon = coordinates(lat, lon)
        self.now = timezone.now()

    def distance(self, lat, lon):
        return distance_km(self.lat, self.lon, lat, lon)

    @cached_property
    def shelters(self):
        nearby = []
        # Latitude bounds exclude rows that cannot be within 20 km.
        for shelter in EvacuationShelter.objects.filter(latitude__range=(self.lat - 0.181, self.lat + 0.181)):
            distance = self.distance(float(shelter.latitude), float(shelter.longitude))
            if distance <= 20:
                nearby.append((distance, shelter))
        return sorted(nearby, key=lambda item: item[0])

    def nearby_shelters(self):
        results = []
        for distance, shelter in self.shelters:
            recent = is_recent(shelter.status_verified_at, self.now, hours=2)
            status = shelter.status if recent else EvacuationShelter.Status.UNKNOWN
            if status == EvacuationShelter.Status.OPEN and shelter.available_spaces == 0:
                status = EvacuationShelter.Status.FULL
            results.append({
                "name": shelter.name, "address": shelter.address,
                "latitude": float(shelter.latitude), "longitude": float(shelter.longitude),
                "distance_km_straight_line": round(distance, 1),
                "status": status, "verified_at": local_timestamp(shelter.status_verified_at),
                "available_spaces": shelter.available_spaces if status == EvacuationShelter.Status.OPEN else None,
                "contact": shelter.contact, "accessibility": shelter.accessibility,
                "source": shelter.source, "source_url": shelter.source_url,
            })
        known_names = {row["name"].strip().casefold() for row in results}
        directory = Shelter.objects.filter(
            status=Shelter.Status.ACTIVE,
            mock_coordinates=False,
            latitude__range=(self.lat - 0.181, self.lat + 0.181),
            longitude__isnull=False,
        )
        nearby = []
        for shelter in directory:
            distance = self.distance(float(shelter.latitude), float(shelter.longitude))
            if distance <= 20 and shelter.resource_name.strip().casefold() not in known_names:
                nearby.append((distance, shelter))
        for distance, shelter in sorted(nearby, key=lambda item: item[0]):
            name_key = shelter.resource_name.strip().casefold()
            if name_key in known_names:
                continue
            known_names.add(name_key)
            results.append({
                "name": shelter.resource_name, "address": shelter.area_location,
                "latitude": float(shelter.latitude), "longitude": float(shelter.longitude),
                "distance_km_straight_line": round(distance, 1),
                "status": EvacuationShelter.Status.UNKNOWN, "verified_at": None,
                "available_spaces": None, "contact": shelter.contact,
                "source": "ทะเบียนศูนย์พักพิง", "source_url": None,
            })
        results.sort(key=lambda row: row["status"] != EvacuationShelter.Status.OPEN)
        return {"status": "available" if results else "no_nearby_data", "shelters": results[:5]}

    def shelter_access_updates(self):
        updates = [{
            "shelter": shelter.name, "notice": shelter.access_notes,
            "verified_at": local_timestamp(shelter.access_verified_at),
            "source": shelter.source, "source_url": shelter.source_url,
        } for _, shelter in self.shelters
            if shelter.access_notes and is_recent(shelter.access_verified_at, self.now, hours=2)]
        return {"status": "available" if updates else "no_verified_updates",
                "full_route_verified": False, "updates": updates[:5]}

    def nearby_water_levels(self):
        try:
            rows = water_feed()
        except (requests.RequestException, ValueError):
            return {"status": "source_unavailable", "source": "ThaiWater (สสน.)", "source_url": THAIWATER_URL}
        nearest = {}
        for row in rows:
            try:
                station = row["station"]
                lat, lon = coordinates(station["tele_station_lat"], station["tele_station_long"])
                distance = self.distance(lat, lon)
                if distance > 30:
                    continue
                measured = parse_datetime(row["waterlevel_datetime"])
                if measured is None:
                    continue
                if timezone.is_naive(measured):
                    measured = measured.replace(tzinfo=BANGKOK)
                level = float(row["waterlevel_msl"])
                if not math.isfinite(level) or level in (-999, 9999, 999999) or measured > self.now:
                    continue
                station_id = station["id"]
                if station_id in nearest and nearest[station_id][1] >= measured:
                    continue
                nearest[station_id] = (distance, measured, {
                    "station": station["tele_station_name"]["th"], "river": row.get("river_name"),
                    "distance_km_straight_line": round(distance, 1), "level_msl_m": level,
                    "measured_at": local_timestamp(measured), "recent": is_recent(measured, self.now, hours=2),
                })
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        readings = [item[2] for item in sorted(nearest.values(), key=lambda item: (not item[2]["recent"], item[0]))[:3]]
        return {"status": "available" if any(row["recent"] for row in readings) else
                ("stale" if readings else "no_nearby_data"),
                "source": "ThaiWater (สสน.)", "source_url": THAIWATER_URL, "readings": readings}

    def context(self):
        return {name: getattr(self, name)() for name in TOOL_DESCRIPTIONS}


def water_feed():
    url = os.getenv("CITIZEN_WATER_LEVEL_URL") or THAIWATER_URL
    key = "citizen-agent:thaiwater-waterlevel"
    cached = cache.get(key)
    if cached is not None:
        return cached
    response = requests.get(url, timeout=(2, 3))
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Unexpected ThaiWater response")
    cache.set(key, payload["data"], timeout=60)
    return payload["data"]
