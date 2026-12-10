from typing import Literal

from pydantic import BaseModel, Field


from ...resource_catalog import LEGACY_RESOURCE_TYPES, RESOURCE_CATALOG


CARGO_TYPES = frozenset(("อาหาร", "น้ำดื่ม", "น้ำสะอาด", "food", "water",
                         "ถุงยังชีพ", "อาหารและสิ่งของยังชีพ"))
ResourceType = Literal[*RESOURCE_CATALOG, *LEGACY_RESOURCE_TYPES, *sorted(CARGO_TYPES)]


class ResourceDemand(BaseModel):
    resource_type: ResourceType
    quantity: int = Field(ge=1, le=100)
    unit: str = "หน่วย"
    basis: str
    confidence: float = Field(ge=0, le=1)


class IncidentAssessment(BaseModel):
    incident_id: int
    mission_type: Literal["RESCUE", "MEDICAL", "RELIEF", "CLEARANCE", "POWER_COMMS", "OTHER"]
    situation_summary: str
    inferred_priority: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]
    demands: list[ResourceDemand]
    constraints: list[str] = []
    missing_information: list[str] = []
    evidence: list[str] = []
    confidence: float = Field(ge=0, le=1)


class DecisionTrace(BaseModel):
    incident_id: int
    priority_score: float
    score_components: dict[str, float]
    extracted_demands: list[ResourceDemand]
    constraints: list[str]
    evidence: list[str]
    missing_information: list[str]
    allocation_reason: str
    sequence_reason: str
    validation_checks: list[str]


class DispatchStep(BaseModel):
    order: int
    incident_id: int
    priority: str
    problem: str
    tambon: str
    amphoe: str
    resource_id: str
    resource_name: str
    quantity: int = Field(gt=0)
    center_lat: float
    center_lon: float
    incident_lat: float
    incident_lon: float
    distance_km: float
    duration_minutes: float | None = None
    route_geometry: list[list[float]] = []
    route_source: Literal["OSRM", "STRAIGHT_LINE"] = "STRAIGHT_LINE"
    score: float
    reason: str
    need_id: str | None = None
    unit: str | None = None
    warehouse_id: str | None = None
    waiting_seconds: int | None = None
    trip_id: str | None = None


class PlanReview(BaseModel):
    executive_summary: str
    critical_risks: list[str] = []
    assumptions: list[str] = []
    recommended_actions: list[str] = []


class ShelterRecommendation(BaseModel):
    incident_id: int
    resource_id: str
    tambon: str
    amphoe: str
    province: str
    straight_line_km: float
    status: Literal["PENDING_CAPACITY_CHECK"] = "PENDING_CAPACITY_CHECK"


class AreaPlan(BaseModel):
    agent_version: str = "resource_agent_v2"
    algorithm: str = "LLM demand extraction + constraint-validated allocation + road routing"
    scope: dict
    incident_count: int
    planned_incident_count: int
    total_allocated: int
    dispatch_steps: list[DispatchStep]
    assessments: list[IncidentAssessment]
    decision_traces: list[DecisionTrace]
    unmet: list[dict]
    stock_summary: list[dict]
    ai_review: PlanReview
    llm_used: bool
    routing_mode: str
    warnings: list[str]
    optimization: dict | None = None
    shelter_recommendations: list[ShelterRecommendation] = Field(default_factory=list)

