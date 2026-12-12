"""Regenerates the synthetic test images in tests/images (RDKit depictions + PIL text).

The PNGs are committed, so this only needs running to change them:
    uv run --no-project --with rdkit --with pillow python tests/make_test_images.py
"""

import os
import sys

from PIL import Image, ImageDraw, ImageFont
from rdkit import Chem
from rdkit.Chem import Draw

out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "images")
os.makedirs(out, exist_ok=True)


def mol_img(smi, size=(350, 280)):
    return Draw.MolToImage(Chem.MolFromSmiles(smi), size=size).convert("RGB")


try:
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf", 26)
    small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22)
except OSError:
    font = small = ImageFont.load_default()

# 1. single clean structure (caffeine)
mol_img("CN1C=NC2=C1C(=O)N(C(=O)N2C)C", (500, 400)).save(f"{out}/single_caffeine.png")

# 2. scheme: A + B -> C, then C -> D, with reagent text and arrows
scheme = Image.new("RGB", (1600, 800), "white")
d = ImageDraw.Draw(scheme)
smis = ["OC(=O)c1ccccc1O", "CC(=O)OC(C)=O", "CC(=O)Oc1ccccc1C(=O)O", "CC(=O)Oc1ccccc1C(=O)OC"]
scheme.paste(mol_img(smis[0]), (20, 60))
d.text((390, 180), "+", fill="black", font=font)
scheme.paste(mol_img(smis[1]), (430, 60))
d.line((800, 200, 1000, 200), fill="black", width=3)
d.polygon([(1000, 190), (1020, 200), (1000, 210)], fill="black")
d.text((810, 150), "H2SO4, 85 °C", fill="black", font=small)
scheme.paste(mol_img(smis[2]), (1040, 60))
d.line((1200, 360, 1200, 460), fill="black", width=3)
d.polygon([(1190, 460), (1200, 480), (1210, 460)], fill="black")
d.text((1220, 390), "MeOH, TMSCHN2", fill="black", font=small)
scheme.paste(mol_img(smis[3]), (1040, 490))
d.text((60, 600), "Scheme 1. Synthesis of aspirin and its methyl ester.", fill="black", font=small)
scheme.save(f"{out}/scheme_aspirin.png")

# 3. page with text and embedded structures (A4-ish at ~150 dpi)
W, H = 1240, 1754
page = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(page)
lorem = (
    "The title compounds were prepared following the general procedure described above. "
    "Yields refer to isolated material after column chromatography on silica gel. "
    "All new compounds were characterised by 1H NMR, 13C NMR and HRMS. "
)
y = 80
d.text((80, y), "2. Results and discussion", fill="black", font=font)
y += 60
for _ in range(9):
    d.text((80, y), lorem[:85], fill="black", font=small)
    d.text((80, y + 30), lorem[85:170], fill="black", font=small)
    y += 70
page_smis = ["c1ccc2[nH]ccc2c1", "CC(C)Cc1ccc(cc1)C(C)C(=O)O", "O=C1CCCN1c1ccccc1"]
for i, s in enumerate(page_smis):
    page.paste(mol_img(s, (300, 240)), (80 + i * 380, y + 20))
    d.text((200 + i * 380, y + 270), f"{i + 1}", fill="black", font=font)
y += 340
d.text((80, y), "Figure 2. Representative substrates 1-3.", fill="black", font=small)
y += 60
for _ in range(6):
    d.text((80, y), lorem[:85], fill="black", font=small)
    d.text((80, y + 30), lorem[85:170], fill="black", font=small)
    y += 70
page.save(f"{out}/page_three_structures.png")

# 4. text-only page, no structures
blank = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(blank)
y = 80
for _ in range(20):
    d.text((80, y), lorem[:85], fill="black", font=small)
    y += 70
blank.save(f"{out}/page_text_only.png")
print("ok", os.listdir(out))
