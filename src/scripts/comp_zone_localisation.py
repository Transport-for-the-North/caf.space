"""
Script to create a composite zone system to compare local zoning to normits zoning.
It will always take the larger of the two zone systems, so that outputs can always be aggregated up to compare.

It uses the local ids to indicate internal/external zones in the final core_zoning lookup, taking all ids
< 2000000 as the internal zones and all other ids as external.

Outputs are always named as {local_name}_{reference_name}_composite.
"""

import sys
import warnings
from pathlib import Path

import geopandas as gpd
import pandas as pd
import numpy as np

from caf.space.zone_translation import ZoneTranslation
from caf.space.zone_correspondence import read_zone_shapefiles
import localisation
from caf.space.inputs import (
    LowerZoneSystemInfo,
    TransZoneSystemInfo,
    ZoneSystemInfo,
    ZoningTranslationInputs,
)

### CONSTANTS ###
LOCAL_NAME = "cumbria_local"
REFERENCE_NAME = "normits"

LOOKUP_PATH = (
    Path(r"D:\normits\data\lookups\output")  # r"I:\NorMITs Localisation\MVP\lookups\{LOCAL_NAME}"
)
OUTPUT_PATH = Path(r"D:\normits\localisation\create_zoning\output")  # r"I:\NorMITs Localisation\MVP\zoning_system\{LOCAL_NAME}"
LOCAL_SHP_PATH = (
    Path(r"D:\normits\data\zones\cumbria_localisation_zones\zoning_cumbria_local_OA.shp")
)
REFERENCE_SHP_PATH = Path(r"Y:\Data Strategy\GIS Shapefiles\NorMITs 2024 zone system\NorMITs zone\v3.3\NorMITs_zoning_v3.3.shp")

# paths to save final zone system
ZONES_PATH = Path(
    rf"Y:\Data Strategy\GIS Shapefiles\NorMITs Localisation\{LOCAL_NAME}_{REFERENCE_NAME}_composite"
)
CORE_PATH = Path(
    rf"I:\Data\Zoning Systems\core_zoning\{LOCAL_NAME}_{REFERENCE_NAME}_composite"
)


### FUNCTIONS ###
def _check_nested(lookup: pd.DataFrame, from_name: str, to_name: str) -> pd.DataFrame | None:
    """Check if the two zoning systems are nested by checking that one of the overlap factors is always (almost) 1."""
    nested = (lookup[f"{from_name}_to_{to_name}"] == 1) | (
        lookup[f"{to_name}_to_{from_name}"] == 1
    )

    debug = lookup.assign(nested=nested)
    unnested = debug.loc[~debug["nested"]]

    if not unnested.empty:
        warnings.warn("Unnested overlaps were found and need to be checked: " f"{unnested}")
        return unnested

    return None


def _create_merge_map(
    lookup: pd.DataFrame, unnested: pd.DataFrame, local_name: str, ref_name: str
) -> dict:
    """Create a merge map for the problematic zones."""
    merge_map = {}
    for local_id in unnested[f"{local_name}_id"].unique():
        related_ref_ids = unnested.loc[
            unnested[f"{local_name}_id"] == local_id,
            f"{ref_name}_id",
        ]
        local_ids_to_combine = lookup.loc[
            lookup[f"{ref_name}_id"].isin(related_ref_ids),
            f"{local_name}_id",
        ].unique()
        for zone in local_ids_to_combine:
            merge_map[zone] = local_id

    return merge_map


def _fix_zoning(zoning_gdf: gpd.GeoDataFrame, merge_map: dict, id_col: str):
    """Fix the zoning by dissolving and merging zones according to the provided merge map."""
    zoning_fixed = zoning_gdf.copy()
    zoning_fixed["merged_id"] = zoning_fixed[id_col].replace(merge_map)
    zoning_fixed = zoning_fixed.dissolve(
        by="merged_id",
        as_index=False,
    )[["merged_id", "geometry"]]
    zoning_fixed = zoning_fixed.merge(
        zoning_gdf.drop(columns="geometry"), left_on="merged_id", right_on=id_col, how="left"
    )
    return zoning_fixed.drop(columns="merged_id")


### Load lookups and spatial data ###
# lookups
lookup_local_normits = pd.read_csv(
    Path(LOOKUP_PATH) / f"{LOCAL_NAME}_to_{REFERENCE_NAME}_lookup.csv"
)

# shapefiles
local_gdf = gpd.read_file(LOCAL_SHP_PATH)
normits_gdf = gpd.read_file(REFERENCE_SHP_PATH)

new_zones_path = Path(OUTPUT_PATH) / LOCAL_NAME / f"{LOCAL_NAME}_merged_zoning.shp"
if not new_zones_path.parent.exists():
    new_zones_path.parent.mkdir(parents=True, exist_ok=True)

### Check if nested and if not, fix the problematic zones ###
# exit if problems are found and cannot be resolved automatically
problems = _check_nested(lookup_local_normits, LOCAL_NAME, REFERENCE_NAME)

if problems is not None:
    merge_ids = _create_merge_map(lookup_local_normits, problems, LOCAL_NAME, REFERENCE_NAME)

    new_zoning_gdf = _fix_zoning(local_gdf, merge_ids, "zone_id")
    new_zoning_gdf.to_file(new_zones_path)
else:
    new_zoning_gdf = local_gdf.copy()
    new_zoning_gdf.to_file(new_zones_path)

# Create a new spatial translation lookup to see if they are now nested
new_zs = TransZoneSystemInfo(
    name=LOCAL_NAME,
    shapefile=new_zones_path,
    id_col="zone_id",
)
ref_zs = TransZoneSystemInfo(
    name=REFERENCE_NAME,
    shapefile=REFERENCE_SHP_PATH,
    id_col="normits_id",
)

config = ZoningTranslationInputs(zone_1=new_zs, zone_2=ref_zs)
new_lookup = ZoneTranslation(config).spatial_translation()

remaining_problems = _check_nested(new_lookup, LOCAL_NAME, REFERENCE_NAME)

if remaining_problems is None:
    print("No problems found, fully nested." "Continuing with composite zone creation.")
else:
    remaining_problems.write(Path(new_zones_path.parent) / "remaining_problems.csv")
    sys.exit(
        "Some zoning issues could not be resolved. Please check and resolve the problematic zones manually before proceeding."
        f"The (attempted) fixed zoning system ({LOCAL_NAME}_merged_zoning.shp), and remaining problems (remaining_problems.csv) have been saved to the folder: {new_zones_path.parent}."
    )


### Make composite zone system ###
# The composite zone system always takes the larger zone based on the nesting comparison.
# if local_to_normits == 1 that means local zone is fully contained within the normits zone, keep normits
# if normits_to_local == 1 that means normits zone is fully contained within the local zone, keep local
comparison = (
    new_lookup[f"{LOCAL_NAME}_to_{REFERENCE_NAME}"]
    >= new_lookup[f"{REFERENCE_NAME}_to_{LOCAL_NAME}"]
)

# TODO: adapt this bit to be more dynamic/usable
composite_gdf = pd.concat(
    [
        normits_gdf.loc[
            normits_gdf["normits_id"].isin(new_lookup.loc[comparison, f"{REFERENCE_NAME}_id"])
        ],
        new_zoning_gdf.loc[
            new_zoning_gdf["zone_id"].isin(new_lookup.loc[~comparison, f"{LOCAL_NAME}_id"])
        ],
    ],
    ignore_index=True,
)
composite_gdf["composite_zone_id"] = (
    composite_gdf["normits_id"].fillna(composite_gdf["zone_id"]).astype(int)
)
composite_gdf["zoning_system"] = np.where(
    composite_gdf["normits_id"].notna(),
    REFERENCE_NAME,
    LOCAL_NAME,
)
composite_gdf["composite_zone_name"] = (
    composite_gdf["lad17cd"].fillna(composite_gdf["zone_name"]).astype(str)
)

composite_gdf = composite_gdf[
    ["composite_zone_id", "composite_zone_name", "zoning_system", "geometry"]
]
composite_gdf = composite_gdf.rename(
    columns={"composite_zone_id": "zone_id", "composite_zone_name": "zone_name"}
)


### Save new composite zoning system ###
for path in [OUTPUT_PATH, ZONES_PATH]:
    Path(path).mkdir(parents=True, exist_ok=True)
    composite_gdf.to_file(f"{path}/{LOCAL_NAME}_{REFERENCE_NAME}_composite.shp")

# create new lookups
local_zs = TransZoneSystemInfo(
    name=LOCAL_NAME,
    shapefile=LOCAL_SHP_PATH,
    id_col="zone_id",
)
comp_zs = TransZoneSystemInfo(
    name=f"{LOCAL_NAME}_{REFERENCE_NAME}_composite",
    shapefile=Path(f"{OUTPUT_PATH}/{LOCAL_NAME}_{REFERENCE_NAME}_composite.shp"),
    id_col="zone_id",
)

config_l = ZoningTranslationInputs(zone_1=local_zs, zone_2=comp_zs)
lookup_l = ZoneTranslation(config_l).spatial_translation()
lookup_l.to_csv(f"{LOOKUP_PATH}/{LOCAL_NAME}_to_composite_lookup.csv", index=False)

config_n = ZoningTranslationInputs(zone_1=ref_zs, zone_2=comp_zs)
lookup_n = ZoneTranslation(config_n).spatial_translation()
lookup_n.to_csv(f"{LOOKUP_PATH}/{REFERENCE_NAME}_to_composite_lookup.csv", index=False)

# Createa a lookup local to composite to identify the internal zones, for the core_zoning
CORE_PATH.mkdir(parents=True, exist_ok=True)

# composite internal zones
local_internal_ids = lookup_l[lookup_l[f"{LOCAL_NAME}_id"] < 2000000][
    f"{LOCAL_NAME}_{REFERENCE_NAME}_composite_id"
]
local_internal_ids = set(local_internal_ids)

composite_core = composite_gdf.drop(columns="geometry")
composite_core["internal"] = composite_core["zone_id"].isin(local_internal_ids)
composite_core["external"] = ~composite_core["internal"]
composite_core = composite_core[["zone_id", "zone_name", "internal", "external"]]

config_core = localisation.CoreZoningConfig(
    name=f"{LOCAL_NAME}_{REFERENCE_NAME}_composite",
    shapefile_path=Path(f"{ZONES_PATH}/{LOCAL_NAME}_{REFERENCE_NAME}_composite.shp"),
    shapefile_id_col="zone_id",
)

composite_core.to_csv(f"{CORE_PATH}/zoning.csv", index=False)
config_core.save_yaml(CORE_PATH / "zoning_meta.yaml")
