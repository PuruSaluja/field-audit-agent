"""Loads ONE tenant's (brand's) standards at a time. Nothing here reads another tenant's files."""

import hashlib
from pathlib import Path

import yaml

from field_audit.core.schemas import Category, Location, Rule, TenantConfig
from field_audit.settings import TENANTS_DIR


def _standards_path(tenant_id: str) -> Path:
    path = (TENANTS_DIR / tenant_id / "standards.yaml").resolve()
    if TENANTS_DIR.resolve() not in path.parents:
        raise ValueError(f"Invalid tenant id: {tenant_id!r}")
    if not path.exists():
        raise FileNotFoundError(f"No standards file for tenant {tenant_id!r}")
    return path


def list_tenants() -> list[str]:
    return sorted(p.name for p in TENANTS_DIR.iterdir() if (p / "standards.yaml").exists())


def load_tenant(tenant_id: str) -> TenantConfig:
    data = yaml.safe_load(_standards_path(tenant_id).read_text(encoding="utf-8"))
    config = TenantConfig.model_validate(data)
    if config.tenant_id != tenant_id:
        raise ValueError(f"standards.yaml declares tenant_id {config.tenant_id!r}, expected {tenant_id!r}")
    return config


def standards_text(tenant_id: str) -> str:
    """The raw YAML, sent to the model verbatim so the prompt prefix stays byte-identical (prompt caching)."""
    return _standards_path(tenant_id).read_text(encoding="utf-8")


def standards_version(config: TenantConfig) -> str:
    """The brand's declared version plus a hash of the exact file, e.g. "1.0+3fa2c1d0", recorded on every audit so a
    report can always be traced to the rules (and deadlines) that applied."""
    digest = hashlib.sha256(standards_text(config.tenant_id).encode("utf-8")).hexdigest()[:8]
    return f"{config.version}+{digest}"


def find_rule(config: TenantConfig, rule_id: str) -> tuple[Category, Rule] | None:
    """The rule with this id and the category it belongs to, or None if this brand has no such rule."""
    return next(((c, r) for c in config.categories for r in c.rules if r.rule_id == rule_id), None)


def get_rule(config: TenantConfig, rule_id: str) -> Rule | None:
    match = find_rule(config, rule_id)
    return match[1] if match else None


def get_rule_category(config: TenantConfig, rule_id: str) -> Category | None:
    match = find_rule(config, rule_id)
    return match[0] if match else None


def get_category(config: TenantConfig, category_id: str) -> Category | None:
    return next((c for c in config.categories if c.id == category_id), None)


def category_name(config: TenantConfig, category_id: str | None) -> str:
    """Display name of a category; empty when the id is missing or unknown."""
    category = get_category(config, category_id) if category_id else None
    return category.name if category else ""


def get_location(config: TenantConfig, location_id: str) -> Location:
    location = next((loc for loc in config.locations if loc.location_id == location_id), None)
    if location is None:
        raise ValueError(f"Location {location_id!r} not found for tenant {config.tenant_id!r}")
    return location
