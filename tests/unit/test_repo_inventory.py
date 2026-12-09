"""Repository inventory: which infrastructure-as-code a repository holds, and the app's shape."""

from app.shared.repo_inventory import detect_inventory, profile_app

CFN = """AWSTemplateFormatVersion: "2010-09-09"
Resources:
  Bucket:
    Type: AWS::S3::Bucket
"""
SAM = """Transform: AWS::Serverless-2016-10-31
Resources:
  Fn:
    Type: AWS::Serverless::Function
"""
K8S = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
"""
COMPOSE = """services:
  web:
    build: .
  db:
    image: mysql:8
"""


def _types(inventory: object) -> list[tuple[str, str]]:
    return [(stack.type, stack.root) for stack in inventory.stacks]  # type: ignore[attr-defined]


def test_terraform_stacks_are_grouped_by_folder_and_importable() -> None:
    paths = ["infra/main.tf", "infra/vars.tf", "infra/modules/net/main.tf", "README.md"]
    inventory = detect_inventory(paths, {})
    assert _types(inventory) == [("terraform", "infra"), ("terraform", "infra/modules/net")]
    assert inventory.has_terraform and inventory.has_iac
    assert inventory.stacks[0].files == ("infra/main.tf", "infra/vars.tf")
    assert inventory.other_iac == ()


def test_templates_are_sniffed_by_content_not_name() -> None:
    files = {
        "cfn/stack.yaml": CFN,
        "sam/template.yaml": SAM,
        "k8s/deploy.yaml": K8S,
        "config/settings.yaml": "debug: true\n",
        "data/sample.json": '{"Type": "not a resource"}',
    }
    inventory = detect_inventory(files, files)
    assert _types(inventory) == [("cloudformation", "cfn"), ("sam", "sam"), ("kubernetes", "k8s")]
    assert not inventory.has_terraform
    assert {stack.type for stack in inventory.other_iac} == {"cloudformation", "sam", "kubernetes"}


def test_marker_files_and_compose() -> None:
    files = {"docker-compose.yml": COMPOSE, "Dockerfile": "FROM python:3.12\n"}
    paths = [
        "cdk/cdk.json",
        "pulumi/Pulumi.yaml",
        "api/serverless.yml",
        "charts/web/Chart.yaml",
        "charts/web/templates/deployment.yaml",  # a Go template, not a manifest
        ".github/workflows/ci.yml",
        *files,
    ]
    inventory = detect_inventory(paths, {**files, "charts/web/templates/deployment.yaml": K8S})
    types = {stack.type for stack in inventory.stacks}
    assert types == {"cdk", "pulumi", "serverless", "helm", "compose", "dockerfile", "ci"}
    assert not inventory.has_terraform
    assert inventory.has_iac  # CDK/Pulumi/Serverless/Helm are infrastructure


def test_app_only_repository_has_no_iac() -> None:
    files = {
        "requirements.txt": "flask==3.0\npymysql\n",
        "README.md": "# Store\nA Flask shop backed by MySQL and Redis.",
        "docker-compose.yml": COMPOSE,
    }
    paths = ["app.py", "templates/index.html", "static/site.css", "models/user.py", *files]
    inventory = detect_inventory(paths, files)
    assert not inventory.has_iac and not inventory.has_terraform
    assert inventory.app.languages == ("Python",)
    assert inventory.app.frameworks == ("Flask",)
    assert inventory.app.databases == ("MySQL", "Redis")
    assert inventory.app.asset_directories == ("static",)
    assert "No infrastructure-as-code was found." in inventory.summary


def test_dictionary_shape_is_bounded_and_json_ready() -> None:
    paths = [f"stack{i}/main.tf" for i in range(30)]
    data = detect_inventory(paths, {}).to_dict()
    assert data["truncated"] is True
    assert len(data["stacks"]) == 20  # type: ignore[arg-type]
    assert data["stacks"][0]["importable"] is True  # type: ignore[index]
    assert set(data) == {"summary", "hasTerraform", "hasIac", "stacks", "app", "truncated"}


def test_profile_ignores_application_source_for_technologies() -> None:
    # Code files count towards languages; only manifests/README name technologies.
    profile = profile_app(["src/a.ts", "src/b.ts", "x.py"], {"src/a.ts": "import express"})
    assert profile.languages == ("TypeScript", "Python")
    assert profile.technologies == ()
