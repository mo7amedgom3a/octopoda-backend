# Naming and tags

## Names

- Terraform identifiers (variables, outputs, locals): singular `snake_case`. Plural only for
  collections (`subnet_ids`).
- Resource labels come from component handles; you cannot change them in the spec. Rename the
  component (`.octo` `was`) instead.

## Tags

Applied through `provider "aws" { default_tags { tags = local.common_tags } }`, so every taggable
resource gets them without repeating a `tags` argument.

| Key | Value | Required |
|-----|-------|----------|
| `Project` | the workload or project name | yes |
| `ManagedBy` | `Terraform` | yes |
| `Environment` | omit: tag values are literal strings and one module serves every environment | no |
| `Owner` / `CostCenter` | only when the person gave one | no |

Octopoda's own `octopoda:managed` / `octopoda:component` tags are added per resource by the exporter
and must not be removed: drift detection relies on them.
