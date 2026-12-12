"""Command-line entry point for the local service library."""
from control_forge.service_library import ServiceLibraryError, list_services, main, publish_service

__all__ = ["ServiceLibraryError", "list_services", "main", "publish_service"]


if __name__ == "__main__":
    raise SystemExit(main())
