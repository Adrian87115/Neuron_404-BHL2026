"""Onboard AI for an aerial ground-patrol drone.

Main entry point: :class:`drone_ai.system.DroneAI`.
"""
from .config import SystemConfig
from .system import DroneAI
from .types import (
    FlightMode,
    GpsFix,
    OperatorCommand,
    SensorFrame,
    VelocitySetpoint,
)

__all__ = [
    "DroneAI",
    "SystemConfig",
    "FlightMode",
    "GpsFix",
    "OperatorCommand",
    "SensorFrame",
    "VelocitySetpoint",
]
