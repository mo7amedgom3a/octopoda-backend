"""ORM <-> domain mappers for catalog. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.catalog.domain import entities as e
from app.modules.catalog.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.CanonicalCategory: m.CanonicalCategoryRow,
    e.CanonicalKind: m.CanonicalKindRow,
    e.CanonicalAttribute: m.CanonicalAttributeRow,
    e.CanonicalKindAttribute: m.CanonicalKindAttributeRow,
    e.CloudProvider: m.CloudProviderRow,
    e.ScopeLevelDef: m.ScopeLevelRow,
    e.Region: m.RegionRow,
    e.ProviderCategory: m.ProviderCategoryRow,
    e.Service: m.ServiceRow,
    e.ResourceType: m.ResourceTypeRow,
    e.ResourceSchemaVersion: m.ResourceSchemaVersionRow,
    e.ResourceAttribute: m.ResourceAttributeRow,
    e.KindMapping: m.KindMappingRow,
    e.CategoryMapping: m.CategoryMappingRow,
    e.ContainmentRule: m.ContainmentRuleRow,
    e.ConnectionRule: m.ConnectionRuleRow,
    e.ConnectionImplementation: m.ConnectionImplementationRow,
    e.CompanionRule: m.CompanionRuleRow,
    e.RegionAvailability: m.RegionAvailabilityRow,
    e.PriceDimension: m.PriceDimensionRow,
    e.Price: m.PriceRow,
    e.PolicyRule: m.PolicyRuleRow,
    e.Icon: m.IconRow,
    e.IconVariant: m.IconVariantRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
