from datetime import date

import pytest

from app.modules.catalog.domain.icons import (
    IconParseError,
    IconSet,
    IconTheme,
    icon_id_for,
    parse_aws_icon_path,
    slugify,
)

SVC = "Architecture-Service-Icons_07312026"
RES = "Resource-Icons_07312026"


def test_service_icon_includes_category_in_key() -> None:
    icon = parse_aws_icon_path(f"{SVC}/Arch_Compute/64/Arch_Amazon-EC2_64.svg")
    assert icon.icon_set is IconSet.SERVICE
    assert icon.key == "aws/service/compute/amazon-ec2"
    assert icon.name == "Amazon EC2"
    assert (icon.category, icon.category_name) == ("compute", "Compute")
    assert (icon.size, icon.theme) == (64, IconTheme.DEFAULT)
    assert icon.release == date(2026, 7, 31)
    assert icon.object_key == "icons/aws/2026-07-31/service/compute/amazon-ec2/64.svg"
    assert icon.storage_prefix == "icons/aws/2026-07-31/service/compute/amazon-ec2/"


def test_service_icon_theme_before_size() -> None:
    icon = parse_aws_icon_path(f"{SVC}/Arch_General-Icons/64/Arch_AWS-Marketplace_Light_64.svg")
    assert icon.theme is IconTheme.LIGHT
    assert icon.object_key.endswith("/64-light.svg")


def test_resource_icon_splits_service_and_resource() -> None:
    icon = parse_aws_icon_path(f"{RES}/Res_Compute/Res_AWS-Lambda_Lambda-Function_48.svg")
    assert icon.key == "aws/resource/aws-lambda/lambda-function"
    assert (icon.name, icon.service_name) == ("Lambda Function", "AWS Lambda")


def test_resource_general_icon_theme_after_size_and_stray_space() -> None:
    dark = parse_aws_icon_path(f"{RES}/Res_General-Icons/Res_48_Dark/Res_Data-Table_48_Dark.svg")
    assert (dark.key, dark.theme, dark.service_name) == ("aws/resource/data-table", IconTheme.DARK, None)
    spaced = parse_aws_icon_path(f"{RES}/Res_Front-End-Web-Mobile/Res_Amazon-Location-Service_Map _48.svg")
    assert spaced.key == "aws/resource/amazon-location-service/map"


def test_group_and_category_icons() -> None:
    vpc = parse_aws_icon_path("Architecture-Group-Icons_07312026/Virtual-private-cloud-VPC_32.svg")
    assert (vpc.icon_set, vpc.key, vpc.size) == (IconSet.GROUP, "aws/group/virtual-private-cloud-vpc", 32)
    cat = parse_aws_icon_path("Category-Icons_07312026/Arch-Category_48/Arch-Category_Compute_48.svg")
    assert (cat.icon_set, cat.key, cat.category) == (IconSet.CATEGORY, "aws/category/compute", "compute")


def test_ids_are_deterministic() -> None:
    a = parse_aws_icon_path(f"{SVC}/Arch_Compute/16/Arch_Amazon-EC2_16.svg")
    b = parse_aws_icon_path(f"{SVC}/Arch_Compute/64/Arch_Amazon-EC2_64.svg")
    assert a.icon_id == b.icon_id == icon_id_for("aws/service/compute/amazon-ec2")
    assert a.variant_id != b.variant_id


def test_slugify_handles_symbols() -> None:
    assert slugify("AWS-Elemental-Appliances-&-Software") == "aws-elemental-appliances-and-software"


@pytest.mark.parametrize(
    "path",
    [
        f"{SVC}/Arch_Compute/64/Arch_Amazon-EC2_64.png",
        "Some-Other-Package_07312026/x_32.svg",
        "Architecture-Group-Icons/VPC_32.svg",  # no release date
    ],
)
def test_rejects_unknown_paths(path: str) -> None:
    with pytest.raises(IconParseError):
        parse_aws_icon_path(path)
