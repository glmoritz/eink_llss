"""
Routers Package
"""

from routers.admin import router as admin_router
from routers.debug import router as debug_router
from routers.device_auth import router as device_auth_router
from routers.devices import router as devices_router
from routers.firmware import admin_router as firmware_admin_router
from routers.firmware import device_router as firmware_device_router
from routers.instances import router as instances_router

__all__ = [
    "admin_router",
    "debug_router",
    "device_auth_router",
    "devices_router",
    "firmware_admin_router",
    "firmware_device_router",
    "instances_router",
]
