#!/usr/bin/env python3
from __future__ import annotations

from .base import AcquisitionProvider
from .boulder_county import BoulderCountyProvider
from .arcgis_rest import ArcGISFeatureServiceProvider
from .colorado_dwr import ColoradoDWRProvider
from .colorado_public_parcels import ColoradoPublicParcelsProvider
from .costilla_county import CostillaCountyProvider
from .denver_county import DenverCountyProvider
from .environmental_arcgis import FEMANFHLProvider, USFWSNWIProvider
from .gmail import GmailProvider
from .govos_publicsearch import GovOSPublicSearchProvider
from .jefferson_county import JeffersonCountyProvider
from .manual import ManualAcquisitionProvider
from .larimer_county import LarimerCountyProvider
from .logan_county import LoganCountyProvider
from .logan_county_gis import LoganCountyGISProvider
from .nebraska_assessors_online import NebraskaAssessorsOnlineProvider
from .nebraska_statewide_parcels import NebraskaStatewideParcelsProvider
from .noaa_swdi import NOAASWDIProvider
from .public_document import PublicDocumentProvider
from .public_frontsteps import PublicFrontStepsLibraryProvider
from .public_sharepoint import PublicSharePointLibraryProvider
from .pueblo_county import PuebloCountyProvider
from .usda_ssurgo import USDASSURGOProvider
from .usda_cdl import USDACDLProvider
from .usda_naip import USDANAIPProvider
from .usgs_3dep import USGS3DEPProvider
from .usgs_3dhp import USGS3DHPProvider
from .valhalla import ValhallaProvider
from .weld_county import WeldCountyProvider
from .weld_gis import WeldCountyGISProvider


def provider_registry() -> dict[str, AcquisitionProvider]:
    providers: list[AcquisitionProvider] = [
        ManualAcquisitionProvider(), GmailProvider(), GovOSPublicSearchProvider(), PublicDocumentProvider(), PublicSharePointLibraryProvider(), PublicFrontStepsLibraryProvider(), ArcGISFeatureServiceProvider(), ColoradoPublicParcelsProvider(), WeldCountyProvider(), PuebloCountyProvider(), JeffersonCountyProvider(), BoulderCountyProvider(), DenverCountyProvider(), LarimerCountyProvider(), LoganCountyProvider(), LoganCountyGISProvider(), NebraskaAssessorsOnlineProvider(), CostillaCountyProvider(), NebraskaStatewideParcelsProvider(), NOAASWDIProvider(),
        WeldCountyGISProvider(), ColoradoDWRProvider(), USDASSURGOProvider(),
        FEMANFHLProvider(), USFWSNWIProvider(), USDACDLProvider(), USDANAIPProvider(), USGS3DEPProvider(), USGS3DHPProvider(), ValhallaProvider(),
    ]
    return {provider.name: provider for provider in providers}


def get_provider(name: str) -> AcquisitionProvider:
    registry = provider_registry()
    try:
        return registry[name]
    except KeyError as exc:
        raise ValueError(f"Unknown provider '{name}'. Available: {', '.join(sorted(registry))}") from exc
