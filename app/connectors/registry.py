"""
app/connectors/registry.py — Service Connector Registry.

Central lookup table mapping service slugs (e.g. "github", "stripe", "slack")
to their respective connector instances.
"""
from app.connectors.base import BaseConnector
from app.connectors.github import GitHubConnector
from app.connectors.slack import SlackConnector
from app.connectors.stripe import StripeConnector
from app.core.exceptions import NotFoundError

# Global registry dictionary
_CONNECTORS: dict[str, BaseConnector] = {
    GitHubConnector.service_name: GitHubConnector(),
    StripeConnector.service_name: StripeConnector(),
    SlackConnector.service_name: SlackConnector(),
}


def get_connector(service_name: str) -> BaseConnector:
    """
    Retrieve the connector instance for a service slug.
    Raises NotFoundError if unsupported.
    """
    connector = _CONNECTORS.get(service_name.lower())
    if not connector:
        supported = ", ".join(_CONNECTORS.keys())
        raise NotFoundError(
            f"Service '{service_name}' is not supported. Supported services: {supported}"
        )
    return connector


def list_connectors() -> list[BaseConnector]:
    """Return all registered service connectors."""
    return list(_CONNECTORS.values())
