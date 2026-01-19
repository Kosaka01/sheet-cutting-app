from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Dict, Any

app = FastAPI(title="Раскрой листового материала")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ────────────────────────────────────────────────
# Модели
# ────────────────────────────────────────────────

class Detail(BaseModel):
    length: int
    width: int
    quantity: int
    can_rotate: bool = True

class CalculateRequest(BaseModel):
    material: str
    details: List[Detail]

# ────────────────────────────────────────────────
# Конфигурация материалов и цен
# ────────────────────────────────────────────────

MATERIALS = {
    "acrylic": {
        "max_length": 3680,
        "max_width": 760,
        "allowed_lengths": [920, 1840, 2760, 3680],
        "price_per_sheet": 6200,   # ₽
    },
    "quartz3200": {
        "max_length": 3200,
        "max_width": 1600,
        "allowed_widths": [800, 1600],
        "price_per_sheet": 24500,  # ₽
    },
    "quartz3000": {
        "max_length": 3000,
        "max_width": 1400,
        "allowed_widths": [700, 1400],
        "price_per_sheet": 21800,  # ₽
    }
}

PRICES = {
    "cutting_per_meter": 120,
    "edging_per_meter": 180,
    "waste_multiplier": 0.45,
    "work_per_detail": 130,
    "markup_percent": 30,
}

# ────────────────────────────────────────────────
# Валидация
# ────────────────────────────────────────────────

def validate_detail(mat: dict, l: int, w: int, idx: int):
    max_l = mat["max_length"]
    max_w = mat["max_width"]
    if l <= 0 or w <= 0:
        raise HTTPException(400, f"Деталь #{idx}: размеры > 0")
    fits_normal  = l <= max_l and w <= max_w
    fits_rotated = w <= max_l and l <= max_w
    if not (fits_normal or fits_rotated):
        raise HTTPException(400, f"Деталь #{idx} ({l}×{w}) не помещается")

# ────────────────────────────────────────────────
# Размещение (простой greedy)
# ────────────────────────────────────────────────

def place_parts(parts, sheet_length, sheet_width):
    sheets = []
    current = {"x": 0, "y": 0, "row_h": 0, "parts": []}

    for p in parts:
        pw, ph = p["w"], p["h"]
        if current["x"] + pw > sheet_length:
            current["y"] += current["row_h"]
            current["x"] = 0
            current["row_h"] = 0
        if current["y"] + ph > sheet_width:
            if current["parts"]:
                sheets.append(current)
            current = {"x": 0, "y": 0, "row_h": 0, "parts": []}

        current["parts"].append({
            "x": current["x"],
            "y": current["y"],
            "w": pw,
            "h": ph,
            "orig_length": p["orig_length"],
            "orig_width": p["orig_width"],
            "rotated": p["rotated"],
        })
        current["x"] += pw
        current["row_h"] = max(current["row_h"], ph)

    if current["parts"]:
        sheets.append(current)

    used_area = sum(p["orig_length"] * p["orig_width"] for p in parts)
    sheet_area = sheet_length * sheet_width
    count = len(sheets)
    waste_pct = round(100 * (1 - used_area / (sheet_area * count)), 1) if count and sheet_area else 0

    total_details = len(parts)
    total_perim_m = sum(2 * (p["orig_length"] + p["orig_width"]) for p in parts) / 1000
    waste_area = sheet_area * count - used_area

    return sheets, count, waste_pct, used_area, total_details, total_perim_m, waste_area

# ────────────────────────────────────────────────
# Эндпоинт
# ────────────────────────────────────────────────

@app.post("/calculate")
def calculate_cutting(req: CalculateRequest):
    if not req.details:
        raise HTTPException(400, "Нет деталей")

    mat_key = req.material
    if mat_key not in MATERIALS:
        raise HTTPException(400, "Неизвестный материал")

    mat = MATERIALS[mat_key]

    # Подготовка деталей + выбор ориентации
    flat = []
    for i, d in enumerate(req.details, 1):
        validate_detail(mat, d.length, d.width, i)
        for _ in range(d.quantity):
            l, w = d.length, d.width
            rotated = False

            if d.can_rotate and w > l:
                h_after = l
                can_rotate = False
                if mat_key == "acrylic":
                    can_rotate = h_after <= mat["max_width"]
                else:
                    can_rotate = any(h_after <= h for h in mat.get("allowed_widths", [mat["max_width"]]))

                if can_rotate:
                    l, w = w, l
                    rotated = True

            flat.append({
                "w": l, "h": w,
                "orig_length": d.length,
                "orig_width": d.width,
                "rotated": rotated
            })

    flat.sort(key=lambda p: p["w"] * p["h"], reverse=True)

    # Выбор размера листа
    if mat_key == "acrylic":
        max_len = max(p["w"] for p in flat) if flat else 0
        sheet_len = next((x for x in sorted(mat["allowed_lengths"]) if x >= max_len), mat["max_length"])
        sheet_wid = mat["max_width"]
    else:
        max_h = max(p["h"] for p in flat) if flat else 0
        sheet_wid = next((x for x in sorted(mat["allowed_widths"]) if x >= max_h), mat["max_width"])
        sheet_len = mat["max_length"]

    sheets, count, waste_pct, used, tot_det, perim_m, waste_area = place_parts(flat, sheet_len, sheet_wid)

    sheet_area_one = sheet_len * sheet_wid

    # Стоимость
    mat_cost   = mat["price_per_sheet"] * count
    cut_cost   = PRICES["cutting_per_meter"] * perim_m
    edge_cost  = PRICES["edging_per_meter"]  * perim_m
    waste_cost = (waste_area / sheet_area_one) * mat["price_per_sheet"] * count * PRICES["waste_multiplier"]
    work_cost  = PRICES["work_per_detail"]   * tot_det

    total_seb = mat_cost + cut_cost + edge_cost + waste_cost + work_cost
    markup_val = total_seb * (PRICES["markup_percent"] / 100)
    client_pr = total_seb + markup_val

    return {
        "sheets": sheets,
        "sheet_length": sheet_len,
        "sheet_width": sheet_wid,
        "sheet_count": count,
        "waste_percent": waste_pct,
        "used_area": used,
        "material_cost": round(mat_cost),
        "cutting_cost": round(cut_cost),
        "edging_cost": round(edge_cost),
        "waste_cost": round(waste_cost),
        "work_cost": round(work_cost),
        "total_cost": round(total_seb),
        "markup": round(markup_val),
        "markup_percent": PRICES["markup_percent"],
        "client_price": round(client_pr),
    }