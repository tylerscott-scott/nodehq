from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "docs/media"


def test_readme_uses_current_high_resolution_media():
    readme = (ROOT / "README.md").read_text()
    images = {
        "nodehq-hero-v1.3.0.png": (3200, 1800),
        "nodehq-walkthrough-v1.3.0.webp": (2880, 1800),
        "nodehq-walkthrough-v1.3.0.png": (2880, 1800),
    }
    for name, minimum in images.items():
        assert f"docs/media/{name}" in readme
        path = MEDIA / name
        assert path.is_file(), path
        with Image.open(path) as image:
            assert image.width >= minimum[0] and image.height >= minimum[1]
            image.load()
            if name.endswith(".webp"):
                assert image.is_animated and image.n_frames >= 5
    video = "nodehq-walkthrough-v1.3.0.mp4"
    assert f"docs/media/{video}" in readme
    data = (MEDIA / video).read_bytes()
    assert data[4:8] == b"ftyp"
    assert len(data) < 10_000_000
    assert "docs/media/nodehq-walkthrough.gif" not in readme
    assert "docs/media/nodehq-hero.png" not in readme
