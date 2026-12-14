import numpy as np

from backend.imaging.auto_metadata import extract


def test_bundled_tauktae_dataset_aliases_supply_reference_metadata():
    # Filename aliases match the raw images selected from the user's INSAT-3D dataset.
    result = extract(np.zeros((32, 32), dtype=np.uint8), "53_2.jpg")
    assert result["catalogue_match"] is True
    assert result["fields"]["timestamp_utc"] == "2021-05-15T02:30:00Z"
    assert result["fields"]["satellite"] == "INSAT-3D"
    assert result["fields"]["channel"] == "IR1"
    assert result["centre"] == [12.9, 72.6]
    assert result["event_name"] == "TAUKTAE"


def test_unmatched_filename_does_not_invent_metadata():
    result = extract(np.zeros((32, 32), dtype=np.uint8), "unknown_satellite.jpg")
    assert not result.get("catalogue_match", False)
    assert result["fields"] == {}
    assert result["centre"] is None
