"""SQLAlchemy schema. See the plan file section 4 for design notes.

Overwrite rule (enforced in the repo layer, not here): verified values are never
replaced by new extractions; conflicts go to a review queue.
"""
from datetime import datetime

from sqlalchemy import (
    Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _ts():
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class Vendor(Base):
    __tablename__ = "vendors"
    id: Mapped[int] = mapped_column(primary_key=True)
    canonical_name: Mapped[str | None] = mapped_column(String(300))
    name_normalized: Mapped[str | None] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    business_type: Mapped[str] = mapped_column(String(20), default="unknown")
    website_url: Mapped[str | None] = mapped_column(Text)
    domain: Mapped[str | None] = mapped_column(String(255))
    city: Mapped[str | None] = mapped_column(String(100))
    locality: Mapped[str | None] = mapped_column(String(150))
    postal_code: Mapped[str | None] = mapped_column(String(10))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    hours: Mapped[dict | None] = mapped_column(JSONB)
    verification_level: Mapped[str] = mapped_column(String(20), default="digitally_listed")
    status: Mapped[str] = mapped_column(String(20), default="active")  # active|merged|rejected|needs_tos_review|removed
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id"))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removal_reason: Mapped[str | None] = mapped_column(Text)
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    contacts: Mapped[list["VendorContact"]] = relationship(back_populates="vendor")
    sources: Mapped[list["VendorSource"]] = relationship(back_populates="vendor")

    __table_args__ = (
        Index("uq_vendors_domain", "domain", unique=True, postgresql_where=text("domain IS NOT NULL")),
        Index("ix_vendors_locality", "locality"),
        Index("ix_vendors_verification", "verification_level"),
        Index(
            "ix_vendors_name_trgm", "name_normalized",
            postgresql_using="gin", postgresql_ops={"name_normalized": "gin_trgm_ops"},
        ),
    )


class VendorSource(Base):
    __tablename__ = "vendor_sources"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(String(30))  # official_site|vendor_submitted|directory|api
    robots_allowed: Mapped[bool | None] = mapped_column(Boolean)
    first_collected_at: Mapped[datetime] = _ts()
    last_collected_at: Mapped[datetime] = _ts()
    vendor: Mapped[Vendor] = relationship(back_populates="sources")
    __table_args__ = (UniqueConstraint("vendor_id", "url"),)


class VendorExtraction(Base):
    __tablename__ = "vendor_extractions"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), index=True)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("vendor_sources.id"))
    method: Mapped[str] = mapped_column(String(20))  # jsonld|html|playwright
    raw_payload: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    extracted_at: Mapped[datetime] = _ts()


class FieldProvenance(Base):
    __tablename__ = "field_provenance"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), index=True)
    extraction_id: Mapped[int | None] = mapped_column(ForeignKey("vendor_extractions.id"))
    field_name: Mapped[str] = mapped_column(String(60))
    value_raw: Mapped[str | None] = mapped_column(Text)
    value_normalized: Mapped[str | None] = mapped_column(Text)
    method: Mapped[str | None] = mapped_column(String(40))
    source_url: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    is_vendor_provided: Mapped[bool] = mapped_column(Boolean, default=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (Index("ix_prov_vendor_field", "vendor_id", "field_name"),)


class VendorContact(Base):
    __tablename__ = "vendor_contacts"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # phone|email
    value_raw: Mapped[str] = mapped_column(Text)
    value_normalized: Mapped[str] = mapped_column(Text)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("vendor_sources.id"))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    vendor: Mapped[Vendor] = relationship(back_populates="contacts")
    __table_args__ = (
        UniqueConstraint("vendor_id", "kind", "value_normalized"),
        Index("ix_contacts_value", "kind", "value_normalized"),
    )


class VendorAddress(Base):
    __tablename__ = "vendor_addresses"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), index=True)
    raw: Mapped[str] = mapped_column(Text)
    normalized: Mapped[str | None] = mapped_column(Text)
    locality: Mapped[str | None] = mapped_column(String(150))
    postal_code: Mapped[str | None] = mapped_column(String(10))
    is_branch: Mapped[bool] = mapped_column(Boolean, default=False)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("vendor_sources.id"))


class Category(Base):
    __tablename__ = "categories"
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(150))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))


class VendorCategory(Base):
    __tablename__ = "vendor_categories"
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"), primary_key=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    evidence: Mapped[dict | None] = mapped_column(JSONB)  # matched keywords + URLs


class Product(Base):
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(primary_key=True)
    name_normalized: Mapped[str] = mapped_column(String(300), unique=True)
    name_raw: Mapped[str] = mapped_column(String(300))


class Brand(Base):
    __tablename__ = "brands"
    id: Mapped[int] = mapped_column(primary_key=True)
    name_normalized: Mapped[str] = mapped_column(String(200), unique=True)
    name_raw: Mapped[str] = mapped_column(String(200))


class VendorProduct(Base):
    __tablename__ = "vendor_products"
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), primary_key=True)
    claim_type: Mapped[str] = mapped_column(String(30))  # listed_on_product_page|mentioned_only
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    evidence_url: Mapped[str | None] = mapped_column(Text)
    evidence_snippet: Mapped[str | None] = mapped_column(Text)


class VendorBrand(Base):
    __tablename__ = "vendor_brands"
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), primary_key=True)
    brand_id: Mapped[int] = mapped_column(ForeignKey("brands.id"), primary_key=True)
    claim_type: Mapped[str] = mapped_column(String(30))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    evidence_url: Mapped[str | None] = mapped_column(Text)
    evidence_snippet: Mapped[str | None] = mapped_column(Text)


class VendorVerification(Base):
    """Append-only history; the latest row mirrors vendors.verification_level."""
    __tablename__ = "vendor_verifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), index=True)
    level: Mapped[str] = mapped_column(String(20))  # digitally_listed|contact_verified|field_verified
    verified_by: Mapped[str | None] = mapped_column(String(150))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    documents: Mapped[dict | None] = mapped_column(JSONB)
    next_verification_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DuplicateCandidate(Base):
    __tablename__ = "duplicate_candidates"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_a_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"))
    vendor_b_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"))
    score: Mapped[float] = mapped_column(Float)
    signals: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|merged|not_duplicate
    reviewed_by: Mapped[str | None] = mapped_column(String(150))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("vendor_a_id", "vendor_b_id"),)  # store with a_id < b_id


class CrawlRun(Base):
    __tablename__ = "crawl_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = _ts()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config: Mapped[dict | None] = mapped_column(JSONB)


class CrawlPage(Base):
    __tablename__ = "crawl_pages"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("crawl_runs.id", ondelete="CASCADE"), index=True)
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id"), index=True)
    url: Mapped[str] = mapped_column(Text)
    # ok|robots_blocked|http_error|timeout|parse_empty|js_required|blocked
    status: Mapped[str] = mapped_column(String(20))
    http_status: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime] = _ts()


class CrawlJob(Base):
    __tablename__ = "crawl_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), index=True)
    state: Mapped[str] = mapped_column(String(20), default="pending")  # pending|running|done|failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = _ts()
    last_error: Mapped[str | None] = mapped_column(Text)
    params: Mapped[dict | None] = mapped_column(JSONB)       # max_pages, max_depth
    created_at: Mapped[datetime] = _ts()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result_status: Mapped[str | None] = mapped_column(String(30))   # ok|failed|skipped_tos_review
    result_reason: Mapped[str | None] = mapped_column(Text)


class ApiUsage(Base):
    """Per-day call counters for paid/quota-limited APIs. Counted BEFORE each call so a crash cannot under-count."""
    __tablename__ = "api_usage"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(30))
    sku: Mapped[str] = mapped_column(String(60))
    day: Mapped[datetime] = mapped_column(Date)
    count: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (UniqueConstraint("provider", "sku", "day"),)


class PlaceCandidate(Base):
    """A discovered Google place. Stores ONLY the place_id (permitted to cache) plus our own bookkeeping.
    No Google-supplied name, address, phone, rating or coordinates are stored here."""
    __tablename__ = "place_candidates"
    id: Mapped[int] = mapped_column(primary_key=True)
    place_id: Mapped[str] = mapped_column(String(300), unique=True)
    # new | ingested | duplicate | blocked | no_website | gone
    status: Mapped[str] = mapped_column(String(20), default="new")
    reason: Mapped[str | None] = mapped_column(Text)
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id"))
    found_by_query: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = _ts()
    last_seen_at: Mapped[datetime] = _ts()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_place_candidates_status", "status", "first_seen_at"),)


class PlacesQuery(Base):
    __tablename__ = "places_queries"
    id: Mapped[int] = mapped_column(primary_key=True)
    query: Mapped[str] = mapped_column(Text, unique=True)
    runs: Mapped[int] = mapped_column(Integer, default=0)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_results: Mapped[int] = mapped_column(Integer, default=0)
    last_new: Mapped[int] = mapped_column(Integer, default=0)
