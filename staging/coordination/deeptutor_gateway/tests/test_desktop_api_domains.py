"""The in-process API has one owner per method and a stable public import."""

import inspect
from dataclasses import is_dataclass

from integrations.deeptutor_shchem_v1 import desktop_facade
from integrations.deeptutor_shchem_v1.desktop_api import contracts


def test_domains_are_disjoint_and_do_not_own_facade_lifecycle():
    facade = desktop_facade.DesktopWorkbenchFacade
    owners = {}
    for cls in facade.__mro__[:-1]:
        for name, member in vars(cls).items():
            if not (inspect.isfunction(member) or isinstance(member, (classmethod, staticmethod, property))):
                continue
            assert name not in owners, f"{name} is already supplied by {owners.get(name)}"
            owners[name] = cls
    for name in ("__init__", "shutdown", "stop_background_readers", "state_store"):
        assert owners[name] is facade
    for name in (
        "search_themes", "search_unified_questions", "list_provider_profiles",
        "save_visual_import_batch", "create_student_profile", "generate_prompt_blueprint",
        "create_paper_preview", "create_preparation_draft",
    ):
        assert owners[name] is not facade
        assert getattr(facade, name) is getattr(owners[name], name)


def test_legacy_value_type_imports_are_identical():
    for name in desktop_facade.__all__:
        value = getattr(desktop_facade, name)
        if is_dataclass(value) or name == "DesktopFacadeError":
            assert value is getattr(contracts, name)
