"""Live tests for POST /segment/ and the unchanged /image2smiles/ contract.

They talk to a running server (default http://localhost:8099, override with DECIMER_API_URL)
and are skipped when none answers. Run with:

    uv run --group dev pytest tests/
    DECIMER_API_URL=http://localhost:8199 uv run --group dev pytest tests/

Expected SMILES are compared after RDKit canonicalisation, so a different but equivalent
SMILES spelling from a newer DECIMER does not fail the test.
"""

import base64
import io
import os
from pathlib import Path

import pytest
import requests
from PIL import Image
from rdkit import Chem

BASE_URL = os.getenv("DECIMER_API_URL", "http://localhost:8099").rstrip("/")
IMAGES = Path(__file__).parent / "images"
TIMEOUT = 300

CAFFEINE = "CN1C=NC2=C1C(=O)N(C)C(=O)N2C"
SCHEME = [  # reading order: top row left to right, then the product below
    "OC(=O)c1ccccc1O",
    "CC(=O)OC(C)=O",
    "CC(=O)Oc1ccccc1C(=O)O",
    "CC(=O)Oc1ccccc1C(=O)OC",
]
PAGE = ["c1ccc2[nH]ccc2c1", "CC(C)Cc1ccc(cc1)C(C)C(=O)O", "O=C1CCCN1c1ccccc1"]


def _server_up() -> bool:
    try:
        requests.get(f"{BASE_URL}/", timeout=3)
        return True
    except requests.RequestException:
        return False


pytestmark = pytest.mark.skipif(not _server_up(), reason=f"no DECIMER server at {BASE_URL}")


def canon(smiles):
    mol = Chem.MolFromSmiles(smiles) if smiles else None
    return Chem.MolToSmiles(mol) if mol else None


def b64(name: str) -> str:
    return base64.b64encode((IMAGES / name).read_bytes()).decode()


def segment(encoded: str, **fields) -> requests.Response:
    return requests.post(f"{BASE_URL}/segment/", data={"encoded_image": encoded, **fields}, timeout=TIMEOUT)


def image2smiles(encoded: str) -> dict:
    data = {"encoded_image": encoded, "is_hand_drawn": "false"}
    return requests.post(f"{BASE_URL}/image2smiles/", data=data, timeout=TIMEOUT).json()


def read_segments(name: str) -> tuple[dict, list]:
    response = segment(b64(name))
    assert response.status_code == 200
    body = response.json()
    smiles = [canon(image2smiles(s["image"])["smiles"]) for s in body["segments"]]
    return body, smiles


def test_status_advertises_segmentation():
    status = requests.get(f"{BASE_URL}/system/status", timeout=10).json()
    assert status["status"] == "ready"
    assert status["accelerator_type"] in {"cpu", "cuda", "metal"}
    assert status["segmentation"] is True
    assert status["segmentation_version"]


def test_single_structure_crop_reads_like_the_whole_image():
    body, smiles = read_segments("single_caffeine.png")
    assert body["count"] == 1 and body["reason"] is None
    assert smiles == [canon(CAFFEINE)]
    assert canon(image2smiles(b64("single_caffeine.png"))["smiles"]) == canon(CAFFEINE)


def test_scheme_gives_each_structure_in_reading_order():
    body, smiles = read_segments("scheme_aspirin.png")
    assert body["count"] == 4
    assert smiles == [canon(s) for s in SCHEME]


def test_page_with_text_gives_only_the_structures():
    body, smiles = read_segments("page_three_structures.png")
    assert body["count"] == 3
    assert smiles == [canon(s) for s in PAGE]


def test_text_only_page_says_why_it_is_empty():
    body = segment(b64("page_text_only.png")).json()
    assert body == {"segments": [], "count": 0, "reason": "no_structures_found"}


def test_bbox_is_x0_y0_x1_y1_inside_the_page():
    name = "page_three_structures.png"
    width, height = Image.open(IMAGES / name).size
    for seg in segment(b64(name)).json()["segments"]:
        x0, y0, x1, y1 = seg["bbox"]
        assert 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
        crop_w, crop_h = Image.open(io.BytesIO(base64.b64decode(seg["image"]))).size
        assert crop_w >= x1 - x0 and crop_h >= y1 - y0  # box mode adds a margin


def test_mask_crop_and_no_expand_still_find_the_structures():
    assert segment(b64("scheme_aspirin.png"), crop="mask").json()["count"] == 4
    assert segment(b64("scheme_aspirin.png"), expand="false").json()["count"] == 4


def test_json_body_is_accepted():
    response = requests.post(f"{BASE_URL}/segment/", json={"encoded_image": b64("scheme_aspirin.png")}, timeout=TIMEOUT)
    assert response.status_code == 200 and response.json()["count"] == 4


def test_unreadable_image_is_a_reason_not_an_error():
    body = segment(base64.b64encode(b"not an image").decode()).json()
    assert body == {"segments": [], "count": 0, "reason": "decode_failed"}


@pytest.mark.parametrize(
    ("data", "status"),
    [
        ({"encoded_image": "%%%"}, 400),
        ({"expand": "true"}, 422),  # no encoded_image
        ({"encoded_image": "QUJD", "crop": "bogus"}, 422),
        ({"encoded_image": "QUJD", "expand": "maybe"}, 422),
    ],
)
def test_bad_requests(data, status):
    assert requests.post(f"{BASE_URL}/segment/", data=data, timeout=30).status_code == status


def test_image2smiles_contract_unchanged():
    body = image2smiles(b64("single_caffeine.png"))
    assert set(body) >= {"smiles", "reason", "classifier_score", "classifier_threshold", "classifier_decision"}
    assert body["reason"] is None and body["classifier_decision"] == "structure_like"
    declined = image2smiles(b64("page_text_only.png"))
    assert declined["smiles"] is None and declined["reason"] == "not_chemical_structure"
