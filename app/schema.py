"""The JSON contract. Key names and order match the agreed sample."""
from typing import Any, Optional

from pydantic import BaseModel, Field

S = Optional[str]
F = Optional[float]


class Header(BaseModel):
    invoice_number: S = None
    invoice_date: S = None
    due_date: S = None
    payment_terms: S = None
    company_code: S = None
    vendor_name: S = None
    vendor_address: S = None
    vendor_tax_id: S = None
    vendor_country: S = None
    vendor_bank_name: S = None
    vendor_account_no: S = None
    vendor_sort_code: S = None
    vendor_iban: S = None
    customer_name: S = None
    customer_address: S = None
    po_number: S = None
    SO_number: S = None
    BL_number: S = None
    reference_number: S = None
    currency: S = None
    subtotal: F = None
    tax_amount: F = None
    tax_percent: F = None
    total_amount: F = None
    document_type: S = None
    document_direction: S = None
    invoice_period_from: S = None
    invoice_period_to: S = None
    vendor_gstin: S = None
    buyer_gstin: S = None
    ship_to_gstin: S = None
    place_of_supply: S = None
    reverse_charge: S = None
    cgst_amount: F = None
    sgst_amount: F = None
    igst_amount: F = None
    cess_amount: F = None
    tcs_amount: F = None
    round_off: F = None
    irn: S = None
    ack_no: S = None
    ack_date: S = None
    vendor_ifsc: S = None
    vendor_state_code: S = None
    buyer_state_code: S = None
    place_of_supply_name: S = None
    gst_type: S = None
    qr_payload: S = None
    einvoice_applicable: Optional[bool] = None


class LineItem(BaseModel):
    line_no: S = None
    description: S = None
    quantity: F = None
    unit: S = None
    unit_price: F = None
    amount: F = None
    tax_percent: F = None
    tax_amount: F = None
    reference_code: S = None
    po_number: S = None
    po_item: S = None
    gl_account: S = None
    cost_center: S = None
    profit_center: S = None
    hsn_code: S = None
    gst_rate: F = None
    cgst_rate: F = None
    cgst_amount: F = None
    sgst_rate: F = None
    sgst_amount: F = None
    igst_rate: F = None
    igst_amount: F = None
    cess_rate: F = None
    cess_amount: F = None


class ExtraField(BaseModel):
    field_name: str
    field_value: str


class Flag(BaseModel):
    field: str
    reason: str
    severity: str  # critical | warning | info
    detail: S = None


class Metadata(BaseModel):
    flags: list[Flag] = Field(default_factory=list)
    model_name: S = None
    prompt_version: S = None
    extraction_source: S = None
    avg_ocr_confidence: F = None
    processing_time_ms: Optional[int] = None
    completed_at: S = None
    source_text_hash: S = None
    pdf_sha256: S = None
    sap_reference: S = None
    pages_total: Optional[int] = None
    pages_read: Optional[int] = None
    languages: list[str] = Field(default_factory=list)


CONFIDENCE_FIELDS = (
    "invoice_number", "invoice_date", "vendor_name", "vendor_tax_id", "po_number", "SO_number",
    "total_amount", "subtotal", "tax_amount", "currency", "document_type",
)


class Result(BaseModel):
    id: str
    status: str  # completed | needs_review | failed
    api_version: str = "1"
    filename: S = None
    pdf_url: S = None
    error: S = None
    page_count: Optional[int] = None
    document_count_estimate: int = 1
    invoice_header: Header = Field(default_factory=Header)
    line_items: list[LineItem] = Field(default_factory=list)
    additional_fields: list[ExtraField] = Field(default_factory=list)
    tax_details: list[dict[str, Any]] = Field(default_factory=list)
    purchase_order_items: list[dict[str, Any]] = Field(default_factory=list)
    confidence: dict[str, F] = Field(default_factory=dict)
    email: Optional[dict[str, Any]] = None
    metadata: Metadata = Field(default_factory=Metadata)
