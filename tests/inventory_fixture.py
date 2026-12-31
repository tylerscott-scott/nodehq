"""Synthetic inputs for the shared inventory snapshot."""

from nodehq.devices import DeviceSnapshot, device_generation


def mock_inventory(monkeypatch, config):
    def read():
        return DeviceSnapshot(device_generation(), config() if callable(config) else config)
    monkeypatch.setattr("nodehq.services.fleet.device_inventory", read)
