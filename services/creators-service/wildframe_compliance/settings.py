"""Base for compliance settings. Right now it adds nothing; the service settings inherit from it."""

from pydantic_settings import BaseSettings


class ComplianceSettingsMixin(BaseSettings):
    pass
