# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""Configure GUI Max network licensing, following Maya's configure-maya-license.py."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path


def find_max_product(products: list[dict], year: str) -> dict:
    matches = [
        product
        for product in products
        if "3DSMAX" in str(product.get("feature_id", "")).replace(" ", "").upper()
        and str(product.get("sel_prod_ver") or product.get("def_prod_ver") or "").startswith(
            f"{year}."
        )
    ]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one registered 3ds Max {year} product, found {len(matches)}")
    return matches[0]


def configure(year: str, server: str) -> None:
    common = Path(os.environ.get("CommonProgramFiles(x86)", r"C:\Program Files (x86)\Common Files"))
    helper = common / "Autodesk Shared/AdskLicensing/Current/helper/AdskLicensingInstHelper.exe"
    if not helper.is_file():
        raise FileNotFoundError(f"Autodesk licensing helper not installed: {helper}")

    def products() -> list[dict]:
        result = subprocess.run(
            [str(helper), "list"], capture_output=True, text=True, check=True, timeout=60
        )
        return json.loads(result.stdout)

    product = find_max_product(products(), year)
    subprocess.run(
        [
            str(helper),
            "change",
            "--pk",
            str(product.get("sel_prod_key") or product["def_prod_key"]),
            "--pv",
            str(product.get("sel_prod_ver") or product["def_prod_ver"]),
            "--lm",
            "NETWORK",
            "--lt",
            "SINGLE",
            "--ls",
            server,
        ],
        check=True,
        timeout=60,
    )
    configured = find_max_product(products(), year)
    if server not in (configured.get("lic_servers") or []):
        raise RuntimeError("Autodesk Licensing did not retain the configured server")
    print(f"Configured network licensing for 3ds Max {year}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--server", required=True, help="Network license server as port@host")
    args = parser.parse_args()
    configure(args.version, args.server)
