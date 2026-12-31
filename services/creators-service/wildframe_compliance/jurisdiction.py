"""The jurisdictions the settings can name: global, EU, US and India."""

from enum import Enum


class Jurisdiction(Enum):
    GLOBAL = "global"
    EU = "eu"
    US = "us"
    IN = "in"
