"""Step 2a: the data contract. Every AI output must fit this shape or it is rejected."""
from datetime import date
from typing import Literal, Optional
from pydantic import BaseModel, Field

Confidence = Literal["high", "medium", "low"]

class Evidence(BaseModel):
    page: Optional[int] = Field(None, description="PDF page the value came from")
    quote: Optional[str] = Field(None, description="Exact line copied from the PDF, for audit")
    confidence: Confidence = "high"

class TextField(Evidence):
    value: Optional[str] = None

class DateField(Evidence):
    value: Optional[date] = Field(None, description="ISO date YYYY-MM-DD")

class AmountField(Evidence):
    value: Optional[float] = None
    unit: Optional[Literal["%", "ppm", "mg/kg"]] = Field(None, description="Unit exactly as printed")
    qualifier: Optional[Literal["<", "ND"]] = Field(None, description="'<' for below-MDL limits or 'ND' for non-detect")

class ReplaceabilityField(Evidence):
    value: Optional[Literal["end_user", "professional", "not_replaceable"]] = None

class DeclarationFields(BaseModel):
    supplier_name: TextField
    part_number: TextField
    issue_date: DateField
    expiry_date: DateField
    signatory: TextField
    battery_replaceability: ReplaceabilityField = ReplaceabilityField()
    lead: AmountField = AmountField()
    cadmium: AmountField = AmountField()
    mercury: AmountField = AmountField()
    packaging_heavy_metals: AmountField = AmountField()

class ComplianceDeclaration(BaseModel):
    doc_id: str = Field(pattern=r"^D\d{2}$", description="D-number from the file name, e.g. D01")
    document_type: Literal["battery_declaration", "packaging_declaration"]
    fields: DeclarationFields


# ---- Regulations: the same contract idea, applied to legal text ----

class RegThreshold(Evidence):
    value: Optional[float] = Field(None, description="Limit as a number, decimal point (0,01 -> 0.01); null if the rule has no numeric limit")
    unit: Optional[Literal["%", "mg/kg"]] = None

class RegDate(Evidence):
    value: date = Field(description="Date the requirement applies from, ISO YYYY-MM-DD")

class RegulationRule(BaseModel):
    reg_id: Literal["BATT-PB", "BATT-CD", "BATT-HG", "BATT-REM", "PPWR-HM"]
    regulation: str
    article: str = Field(description="Where the requirement is, e.g. 'Art. 6(1); Annex I, entry 3'")
    requirement: str = Field(description="One plain sentence")
    scope: str = Field(description="What the rule covers, as written in the text")
    threshold: RegThreshold
    applies_from: RegDate
