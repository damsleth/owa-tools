"""Explicit destinations permitted to receive SharePoint media credentials."""
import re
from urllib.parse import urlsplit

from owa_core.errors import UsageError


def trusted_url(url, *, sharepoint_only=False):
    """Require HTTPS and a plain Microsoft SharePoint or media authority."""
    try:
        sp = urlsplit(url)
        host = sp.hostname or ""
        spo = re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.sharepoint\.com", host)
        media = re.fullmatch(r"[a-z0-9-]+-mediap\.svc\.ms", host)
        valid = (sp.scheme == "https" and sp.netloc.lower() == host
                 and (spo or (media and not sharepoint_only)))
    except ValueError:
        valid = False
    if not valid:
        raise UsageError("URL must use HTTPS and an allowed Microsoft SharePoint or media host")
    return host


def trusted_region(region):
    """Regions are hostnames, never URLs, ports, or paths."""
    host = trusted_url("https://" + region)
    if not re.fullmatch(r"[a-z0-9-]+-mediap\.svc\.ms", host) or host != region.lower():
        raise UsageError("region must be an allowed Microsoft media hostname")
    return host
