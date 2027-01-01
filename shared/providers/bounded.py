"""Providers whose every network call can be routed through a BoundedTransport.

An adapter belongs here only after its code was read and a test drives it
through the transport. Anything else is refused: an adapter that opens its own
connection or a browser would escape the limits. Membership does not enable live
reconstruction, which stays disabled in reconstruct_provider_data.py.
"""
from __future__ import annotations

from typing import Callable

from .arcgis_rest import ArcGISRESTClient
from .base import AcquisitionProvider, ProviderError
from .bounded_http import BoundedTransport
from .environmental_arcgis import FEMANFHLProvider, USFWSNWIProvider
from .noaa_swdi import NOAASWDIProvider
from .usda_cdl import CropScapeClient, CroplandCROSImageClient, USDACDLProvider
from .usda_naip import USDANAIPProvider
from .usda_ssurgo import SoilDataAccessClient, USDASSURGOProvider
from .usgs_3dep import USGS3DEPImageStatisticsClient, USGS3DEPProvider, USGSElevationPointClient
from .usgs_3dhp import USGS3DHPProvider


def _cdl(transport: BoundedTransport) -> USDACDLProvider:
    def pause(seconds: float) -> None:
        transport.cancel.wait(min(seconds, transport.check()))

    provider = USDACDLProvider(CropScapeClient(transport.open, sleeper=pause), CroplandCROSImageClient(transport.open))
    provider._prefer_image_service = True  # as when constructed without clients
    return provider


# name -> (hosts the adapter needs, constructor)
BOUNDED_PROVIDERS: dict[str, tuple[frozenset[str], Callable[[BoundedTransport], AcquisitionProvider]]] = {
    "fema-nfhl": (frozenset({"hazards.fema.gov"}), lambda t: FEMANFHLProvider(ArcGISRESTClient(t.open))),
    "usfws-nwi": (frozenset({"fwspublicservices.wim.usgs.gov"}), lambda t: USFWSNWIProvider(ArcGISRESTClient(t.open))),
    "usda-naip": (frozenset({"apps.geo.fpac.usda.gov"}), lambda t: USDANAIPProvider(ArcGISRESTClient(t.open))),
    "usgs-3dhp": (frozenset({"3dhp.nationalmap.gov"}), lambda t: USGS3DHPProvider(ArcGISRESTClient(t.open))),
    "usda-ssurgo": (frozenset({"sdmdataaccess.sc.egov.usda.gov"}),
                    lambda t: USDASSURGOProvider(SoilDataAccessClient(t.open))),
    "usgs-3dep": (frozenset({"epqs.nationalmap.gov", "elevation.nationalmap.gov"}),
                  lambda t: USGS3DEPProvider(USGSElevationPointClient(t.open), USGS3DEPImageStatisticsClient(t.open))),
    "noaa-swdi": (frozenset({"www.ncei.noaa.gov"}), lambda t: NOAASWDIProvider(t.open)),
    "usda-cdl": (frozenset({"nassgeodata.gmu.edu", "pdi.scinet.usda.gov"}), _cdl),
}


def bounded_hosts(name: str) -> frozenset[str]:
    """Hosts to allow for a provider, or a refusal if it cannot be bounded."""
    try:
        return BOUNDED_PROVIDERS[name][0]
    except KeyError:
        raise ProviderError(f"Provider '{name}' cannot run with enforced network limits") from None


def bounded_provider(name: str, transport: BoundedTransport) -> AcquisitionProvider:
    bounded_hosts(name)
    return BOUNDED_PROVIDERS[name][1](transport)
