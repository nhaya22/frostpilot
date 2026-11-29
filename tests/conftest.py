import pytest

from frostpilot.config import get_settings
from frostpilot.geo.network import load_from_settings
from frostpilot.sim.scenario import load_scenario, scenario_path


@pytest.fixture(scope="session")
def cfg():
    return get_settings()


@pytest.fixture(scope="session")
def net(cfg):
    return load_from_settings(cfg)


@pytest.fixture
def scenario(cfg, net):
    def _load(name):
        return load_scenario(scenario_path(cfg.scenario_dir, name), net)
    return _load
