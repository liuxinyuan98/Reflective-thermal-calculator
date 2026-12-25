#!/usr/bin/env python3
"""反射隔热涂料等效热阻计算（与网页计算器同源）。

标准：
  JGJ/T 359-2015  附录 B.0.1 污染修正、表 C.0.1 / C.0.2 查表
  DBJ 13-62-2019  表 4.1.14 当量附加热阻、附录 H.0.1 污染修正
  GB 50176-2016   Ri = 0.11、Re = 0.04

模式：
  full     默认，完整计算（中间量 + 查表 + 折算 + 结论）
  precalc  仅中间量（TSR、污染修正 ρc、墙体 ΣR / K），不查表；用于用户上传了
           本技能未内置的地方标准、需按原文人工取值的情形

用法：
  python calculate.py --input case.json
  python calculate.py --json '{"standard":"JGJ/T 359-2015", ...}'
  python calculate.py < case.json
  python calculate.py --list-standards
  python calculate.py --list-materials

只读标准输入与指定 JSON，不联网，不写文件；结果以 JSON 打印到 stdout。
输入按 UTF-8 读取（带 BOM 也可），输出一律 UTF-8，与系统代码页无关。
"""

from __future__ import annotations

import argparse
import json
import math
import sys

RI = 0.11
RE = 0.04
R_SURF = RI + RE

STD_JGJ = "JGJ/T 359-2015"
STD_FJ = "DBJ 13-62-2019 福建"

STANDARDS = {
    STD_JGJ: {
        "name": "JGJ/T 359-2015 建筑反射隔热涂料应用技术规程",
        "scope": "全国；适用于夏热冬冷、夏热冬暖（北区、南区）的外墙与屋面",
        "needs_zone": True,
        "needs_wall": True,
        "elements": ["外墙", "屋面"],
    },
    STD_FJ: {
        "name": "DBJ 13-62-2019 福建省居住建筑节能设计标准",
        "scope": "仅福建省新建、扩建、改建居住建筑；只看 ρ′，不分 K 档",
        "needs_zone": False,
        "needs_wall": False,
        "elements": ["外墙"],
    },
}

ZONE_ALIASES = {
    "夏热冬冷": "夏热冬冷",
    "夏热冬冷地区": "夏热冬冷",
    "夏热冬暖(北区)": "夏热冬暖(北区)",
    "夏热冬暖（北区）": "夏热冬暖(北区)",
    "夏热冬暖北区": "夏热冬暖(北区)",
    "北区": "夏热冬暖(北区)",
    "夏热冬暖(南区)": "夏热冬暖(南区)",
    "夏热冬暖（南区）": "夏热冬暖(南区)",
    "夏热冬暖南区": "夏热冬暖(南区)",
    "南区": "夏热冬暖(南区)",
}

ZONES = ["夏热冬冷", "夏热冬暖(北区)", "夏热冬暖(南区)"]

# 表 C.0.1 外墙：气候区 -> [(K下限, K上限, [ρc 四档 Req])]
TABLE_C01 = {
    "夏热冬冷": [
        (1.2, 1.5, (0.19, 0.16, 0.12, 0.07)),
        (1.0, 1.2, (0.24, 0.20, 0.15, 0.09)),
        (0.7, 1.0, (0.28, 0.23, 0.18, 0.11)),
        (0.0, 0.7, (0.40, 0.34, 0.25, 0.16)),
    ],
    "夏热冬暖(北区)": [
        (2.0, 2.5, (0.17, 0.13, 0.07, 0.04)),
        (1.5, 2.0, (0.21, 0.17, 0.09, 0.06)),
        (0.7, 1.5, (0.29, 0.22, 0.12, 0.07)),
        (0.0, 0.7, (0.61, 0.48, 0.25, 0.16)),
    ],
    "夏热冬暖(南区)": [
        (2.0, 2.5, (0.27, 0.17, 0.10, 0.04)),
        (1.5, 2.0, (0.33, 0.21, 0.13, 0.06)),
        (0.7, 1.5, (0.44, 0.29, 0.17, 0.07)),
        (0.0, 0.7, (0.95, 0.61, 0.36, 0.16)),
    ],
}

# 表 C.0.2 屋面
TABLE_C02 = {
    "夏热冬冷": [
        (0.8, 1.0, (0.43, 0.33, 0.25, 0.18)),
        (0.6, 0.8, (0.54, 0.42, 0.31, 0.22)),
        (0.4, 0.6, (0.71, 0.56, 0.42, 0.29)),
        (0.0, 0.4, (1.07, 0.83, 0.63, 0.44)),
    ],
    "夏热冬暖(北区)": [
        (0.8, 1.0, (0.67, 0.43, 0.25, 0.18)),
        (0.6, 0.8, (0.83, 0.54, 0.31, 0.22)),
        (0.4, 0.6, (1.11, 0.71, 0.42, 0.29)),
        (0.0, 0.4, (1.67, 1.07, 0.63, 0.44)),
    ],
    "夏热冬暖(南区)": [
        (0.8, 1.0, (1.00, 0.67, 0.43, 0.18)),
        (0.6, 0.8, (1.25, 0.83, 0.54, 0.22)),
        (0.4, 0.6, (1.67, 1.11, 0.71, 0.29)),
        (0.0, 0.4, (2.50, 1.67, 1.07, 0.44)),
    ],
}

RHO_EDGES = (0.30, 0.40, 0.50, 0.60)
RHO_LABELS = ("ρc≤0.30", "0.30<ρc≤0.40", "0.40<ρc≤0.50", "0.50<ρc≤0.60")
FJ_TABLE = ((0.40, 0.20), (0.60, 0.15))

A_COEF = 11.384
A_EXP = -0.6241

# 与网页计算器同源的材料库（只保留计算用到的 lambda、alpha）
MATERIALS = {
    "钢筋混凝土": (1.740, 1.00),
    "碎石/细石混凝土": (1.510, 1.00),
    "烧结多孔砖、烧结空心砖": (0.580, 1.00),
    "烧结普通砖砌体": (0.810, 1.00),
    "蒸压加气混凝土砌块 B06": (0.190, 1.25),
    "蒸压加气混凝土砌块 B07": (0.220, 1.25),
    "水泥砂浆": (0.930, 1.00),
    "石灰水泥砂浆": (0.870, 1.00),
    "聚合物抗裂砂浆": (0.930, 1.00),
    "聚合物水泥防水浆料": (0.930, 1.00),
    "干混砂浆": (0.930, 1.00),
    "耐碱玻纤网格布": (0.070, 1.00),
    "保温抹灰石膏砂浆": (0.078, 1.25),
    "无机保温砂浆 II 型": (0.072, 1.25),
    "无机轻集料保温砂浆 I 型": (0.070, 1.25),
    "膨胀玻化微珠保温砂浆": (0.070, 1.25),
    "无机轻集料保温板 I 型": (0.060, 1.20),
    "挤塑聚苯板 XPS": (0.030, 1.10),
    "模塑聚苯板 EPS": (0.039, 1.10),
    "岩棉板": (0.040, 1.20),
    "聚氨酯硬泡": (0.024, 1.10),
    "石材/花岗岩": (3.490, 1.00),
}


class CalcError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _norm(text: str) -> str:
    return "".join(ch for ch in str(text) if not ch.isspace() and ch not in "-_/\\·、,，")


def resolve_material(name: str):
    if name in MATERIALS:
        return MATERIALS[name]
    key = _norm(name)
    hits = [k for k in MATERIALS if _norm(k) == key]
    if not hits:
        hits = [k for k in MATERIALS if key and (key in _norm(k) or _norm(k) in key)]
    if len(hits) == 1:
        return MATERIALS[hits[0]]
    return None


def resolve_standard(raw: str) -> str:
    text = str(raw or "").strip()
    up = text.upper().replace(" ", "")
    if not up:
        raise CalcError("standard_missing", "缺少计算标准")
    if "JGJ" in up or "359" in up or text in ("行标", "行业标准"):
        return STD_JGJ
    if "DBJ" in up or "13-62" in up or "福建" in text:
        return STD_FJ
    raise CalcError(
        "standard_unsupported",
        "本技能未内置该标准。可用标准：" + "；".join(STANDARDS),
    )


def resolve_zone(raw: str):
    text = str(raw or "").strip()
    if not text:
        return None
    if text in ZONE_ALIASES:
        return ZONE_ALIASES[text]
    clean = text.replace("地区", "").replace("（", "(").replace("）", ")")
    if clean in ZONE_ALIASES:
        return ZONE_ALIASES[clean]
    return None


def num(value, field: str, *, lo=None, hi=None):
    if value is None or value == "":
        raise CalcError("missing_field", f"缺少输入：{field}")
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise CalcError("invalid_field", f"{field} 必须是数字，收到 {value!r}")
    if not math.isfinite(v):
        raise CalcError("invalid_field", f"{field} 必须是有限数字")
    if lo is not None and v < lo - 1e-12:
        raise CalcError("invalid_field", f"{field} 不能小于 {lo}，收到 {v}")
    if hi is not None and v > hi + 1e-12:
        raise CalcError("invalid_field", f"{field} 不能大于 {hi}，收到 {v}")
    return v


def a_coef(rho: float, standard: str) -> tuple[float, bool]:
    """返回 (a, capped)。福建 ρ≥0.5 时 a 取 1.0；行标按拟合式不设上限。"""
    if standard == STD_FJ and rho >= 0.5 - 1e-12:
        return 1.0, True
    if rho <= 0:
        return 1.0, False
    return A_COEF * (rho * 100) ** A_EXP, False


def pick_rho_idx(rho: float):
    for i, edge in enumerate(RHO_EDGES):
        if rho <= edge + 1e-12:
            return i
    return -1


def lookup_jgj(zone: str, k: float, rho: float, element: str):
    idx = pick_rho_idx(rho)
    out = {"req": None, "k_band": "", "rho_band": "", "why": ""}
    if idx < 0:
        out["rho_band"] = "ρc>0.60（超表）"
        out["why"] = "ρc 超过 0.60，表格未覆盖；请核对 TSR 与污染变化率"
        return out
    out["rho_band"] = RHO_LABELS[idx]
    rows = (TABLE_C01 if element == "外墙" else TABLE_C02)[zone]
    for lo, hi, vals in rows:
        if (lo == 0.0 and k <= hi + 1e-12) or (lo < k <= hi + 1e-12):
            out["k_band"] = f"K≤{hi:g}" if lo == 0.0 else f"{lo:g}<K≤{hi:g}"
            out["req"] = vals[idx]
            return out
    max_k = rows[0][1]
    out["k_band"] = f"K={k:.2f} 超表"
    if k > max_k:
        out["why"] = (
            f"K={k:.2f} 超出该气候区表格上限（K≤{max_k:g}）；"
            + (
                "夏热冬冷地区只覆盖 K≤1.5，若原设计有保温层请核对是否漏算构造层，否则该标准不适用"
                if zone == "夏热冬冷"
                else "请核对墙体构造是否漏算，或改用其他标准"
            )
        )
    else:
        out["why"] = f"K={k:.2f} 低于表格下限"
    return out


def lookup_fj(rho: float):
    out = {"req": None, "rho_band": "", "k_band": "—（不分 K 档）", "why": ""}
    for edge, val in FJ_TABLE:
        if rho <= edge + 1e-12:
            out["rho_band"] = f"ρ′≤{edge:.2f}"
            out["req"] = val
            return out
    out["rho_band"] = "ρ′>0.60（超表）"
    out["why"] = "ρ′ 超过 0.60，表 4.1.14 未覆盖；请核对 TSR 与污染变化率"
    return out


def fx(value, digits=3) -> str:
    if value is None or not isinstance(value, (int, float)) or not math.isfinite(value):
        return "—"
    return f"{value:.{digits}f}"


def calculate(payload: dict) -> dict:
    project = str(payload.get("project") or "项目").strip() or "项目"
    precalc = str(payload.get("mode") or "full").strip().lower() in ("precalc", "pre", "中间量", "仅中间量")
    std = resolve_standard(payload.get("standard") or (STD_JGJ if precalc else None))

    warnings: list[dict] = []

    # 涂层
    coating = payload.get("coating") or {}
    mode = str(coating.get("mode") or "single").strip().lower()
    if mode in ("复合", "composite", "mid", "双涂层", "中涂+面漆"):
        mode = "composite"
    elif mode in ("单层", "single", "face"):
        mode = "single"
    else:
        raise CalcError("invalid_field", "coating.mode 只能是 single 或 composite")

    tsr_face = num(coating.get("tsr_face"), "coating.tsr_face", lo=0, hi=1)
    if mode == "composite":
        tsr_mid = num(coating.get("tsr_mid"), "coating.tsr_mid", lo=0, hi=1)
        tau = 0.5 if coating.get("tau") in (None, "") else num(coating.get("tau"), "coating.tau", lo=0, hi=1)
        tsr_total = tsr_face + (1 - tsr_face) * tau * tsr_mid
        warnings.append({
            "code": "composite_estimate",
            "message": "中涂+面漆按两块独立样板合成估算，τ 取经验值；有复合样板实测值时应直接用实测 TSR 的 single 模式",
        })
    else:
        tsr_mid = None
        tau = None
        tsr_total = tsr_face

    tsr_total = min(1.0, max(0.0, tsr_total))

    # 污染修正
    pollution = payload.get("pollution") or {}
    source = str(pollution.get("source") or "").strip().lower()
    if source in ("变化率", "rate", "变化率%", "降幅"):
        source = "rate"
    elif source in ("tsr", "实测", "污染后tsr", "污染后 TSR 实测"):
        source = "tsr"
    elif source in ("est", "估算", "规范估算", "按规范估算"):
        source = "est"
    else:
        raise CalcError("missing_field", "pollution.source 需为 rate（污染后变化率）、tsr（污染后 TSR 实测）或 est（按规范估算）")

    a_val = None
    capped = False
    rho_before = None
    rho_c = None
    if source == "tsr":
        tsr_poll = num(pollution.get("tsr_polluted"), "pollution.tsr_polluted", lo=0, hi=1)
        rho_c = 1.0 - tsr_poll
    elif source == "rate":
        rate = num(pollution.get("rate_percent"), "pollution.rate_percent", lo=0, hi=100)
        tsr_poll = min(1.0, max(0.0, tsr_total * (1 - rate / 100.0)))
        rho_c = 1.0 - tsr_poll
    else:
        rho_before = 1.0 - tsr_total
        a_val, capped = a_coef(rho_before, std)
        rho_c = min(1.0, max(0.0, rho_before * a_val))
        tsr_poll = 1.0 - rho_c

    rho_before = 1.0 - tsr_total if rho_before is None else rho_before
    if rho_before >= 0.5 - 1e-9:
        warnings.append({
            "code": "dark_coating_standard_diff",
            "message": (
                f"污染前吸收系数 ρ={rho_before:.3f}（≥0.5，深色涂料）。"
                f"行标按拟合式折减，福建 H.0.1 规定 ρ≥0.5 时 a 取 1.0；换标准结果可能不同，报审前与设计院确认口径"
            ),
        })

    zone_in = payload.get("zone")
    zone = None
    if precalc:
        zone = resolve_zone(zone_in)
    elif STANDARDS[std]["needs_zone"]:
        zone = resolve_zone(zone_in)
        if zone is None:
            raise CalcError(
                "zone_unsupported",
                "缺少或无法识别气候区。JGJ/T 359-2015 只覆盖：夏热冬冷、夏热冬暖(北区)、夏热冬暖(南区)；"
                "严寒、寒冷地区不在查表范围内",
            )

    element_in = str(payload.get("element") or "外墙").strip() or "外墙"
    if std == STD_FJ:
        if element_in not in ("外墙", "屋面"):
            raise CalcError("invalid_field", "element 只能是 外墙 或 屋面")
        if element_in != "外墙":
            warnings.append({
                "code": "fj_wall_only",
                "message": "福建地标表 4.1.14 对屋面与外墙同值，但本工具按业务口径只算外墙，已按外墙处理",
            })
        element = "外墙"
    else:
        if element_in not in ("外墙", "屋面"):
            raise CalcError("invalid_field", "element 只能是 外墙 或 屋面")
        element = element_in

    # 墙体构造
    layers_out: list[dict] = []
    sum_r = None
    k_val = None
    if std == STD_JGJ:
        raw_layers = payload.get("layers")
        if not raw_layers:
            raw_layers = []
        if not isinstance(raw_layers, list) or (not raw_layers and not precalc):
            raise CalcError("layers_required", "JGJ/T 359-2015 需要墙体构造层（不含涂料层）")
        sum_r = 0.0
        for i, item in enumerate(raw_layers, 1):
            if not isinstance(item, dict):
                raise CalcError("invalid_field", f"第 {i} 层构造格式不对")
            name = str(item.get("name") or f"构造层{i}")
            thick = num(item.get("thickness_mm"), f"第 {i} 层 thickness_mm", lo=0, hi=2000)
            lam = item.get("lambda")
            alpha = item.get("alpha")
            if lam in (None, "") or alpha in (None, ""):
                mat = resolve_material(name)
                if mat is None:
                    raise CalcError(
                        "material_unknown",
                        f"材料「{name}」不在内置库，请补充 lambda 与 alpha",
                    )
                lam = mat[0] if lam in (None, "") else lam
                alpha = mat[1] if alpha in (None, "") else alpha
            lam = num(lam, f"第 {i} 层 lambda", lo=0)
            alpha = num(alpha, f"第 {i} 层 alpha", lo=0)
            r = thick / 1000.0 / (lam * alpha) if lam > 0 and alpha > 0 else 0.0
            sum_r += r
            layers_out.append({
                "name": name, "thickness_mm": thick,
                "lambda": lam, "alpha": alpha, "r": round(r, 6),
            })
        if not raw_layers:
            sum_r = None
        else:
            r0 = sum_r + R_SURF
            k_val = 1.0 / r0 if r0 > 0 else None
            if k_val is None:
                raise CalcError("invalid_field", "墙体总热阻为 0，请检查构造层")
    else:
        layers_out = []

    # 查表
    if precalc:
        q = {"req": None, "k_band": "", "rho_band": "", "why": ""}
    elif std == STD_JGJ:
        q = lookup_jgj(zone, k_val, rho_c, element)
    else:
        q = lookup_fj(rho_c)

    req = q["req"]
    k_prime = None
    sum_r_with_req = None
    if req is not None:
        if std == STD_JGJ and k_val is not None:
            sum_r_with_req = sum_r + req
            k_prime = 1.0 / ((sum_r + R_SURF) + req)
    if req is None and not precalc:
        warnings.append({"code": "out_of_table", "message": q["why"] or q["rho_band"]})

    if source == "est":
        warnings.append({"code": "estimate_used", "message": "ρc 由规范估算公式推得，非实测值，计算书需注明估算"})

    # 设计要求
    design = payload.get("design") or {}
    d_req = None if design.get("req") in (None, "") else num(design.get("req"), "design.req", lo=0)
    d_k = None if design.get("k_limit") in (None, "") else num(design.get("k_limit"), "design.k_limit", lo=0)

    # 保温层（折算厚度）
    ins = payload.get("insulation") or {}
    ins_name = str(ins.get("name") or "").strip()
    ins_lam = ins.get("lambda")
    ins_alpha = ins.get("alpha")
    if ins_name and (ins_lam in (None, "") or ins_alpha in (None, "")):
        mat = resolve_material(ins_name)
        if mat is None:
            raise CalcError("material_unknown", f"保温材料「{ins_name}」不在内置库，请补充 lambda 与 alpha")
        ins_lam = mat[0] if ins_lam in (None, "") else ins_lam
        ins_alpha = mat[1] if ins_alpha in (None, "") else ins_alpha
    ins_lam = None if ins_lam in (None, "") else num(ins_lam, "insulation.lambda", lo=0)
    ins_alpha = None if ins_alpha in (None, "") else num(ins_alpha, "insulation.alpha", lo=0)
    ins_ready = bool(ins_lam and ins_alpha)

    equiv_mm = None
    need_mm = None
    gap = None
    if req is not None and ins_ready:
        equiv_mm = req * ins_lam * ins_alpha * 1000.0

    # 结论
    verdict_code = "no_design_target"
    verdict = ""
    if precalc:
        verdict_code = "precalc"
        verdict = "仅计算污染修正与中间量，未查表"
    elif req is None:
        verdict_code = "out_of_table"
        verdict = f"无法查表：{q['why'] or q['rho_band']}"
    elif d_req is not None and d_req > 0:
        gap = d_req - req
        if gap <= 1e-9:
            verdict_code = "fully_replace"
            verdict = f"等效热阻 {fx(req, 2)} ≥ 原设计热阻 {fx(d_req, 3)}，本涂料可完全替代原设计保温层"
            if ins_ready:
                verdict += f"（相当于 {fx(equiv_mm, 1)} mm {ins_name or '保温层'} 的热阻）"
        else:
            verdict_code = "partial"
            if ins_ready:
                need_mm = gap * ins_lam * ins_alpha * 1000.0
                verdict = (
                    f"等效热阻 {fx(req, 2)} < 原设计热阻 {fx(d_req, 3)}，缺口 {fx(gap, 3)}；"
                    f"需再配约 {fx(need_mm, 1)} mm {ins_name or '保温层'}"
                )
            else:
                verdict = f"等效热阻 {fx(req, 2)} < 原设计热阻 {fx(d_req, 3)}，缺口 {fx(gap, 3)}，未能完全替代"
    elif std == STD_JGJ and d_k is not None and d_k > 0 and k_prime is not None:
        if k_prime <= d_k + 1e-9:
            verdict_code = "k_ok"
            verdict = f"折算后 K′ = {fx(k_prime, 2)} ≤ 设计限值 {fx(d_k, 2)}，满足"
        else:
            verdict_code = "k_fail"
            verdict = f"折算后 K′ = {fx(k_prime, 2)} > 设计限值 {fx(d_k, 2)}，不满足"
    elif std == STD_FJ and d_k is not None and d_k > 0:
        verdict_code = "fj_no_k"
        verdict = "福建地标给出当量附加热阻，不做 K′ 折算；请改填原设计热阻 R 来判断替代性"
    else:
        if std == STD_FJ:
            verdict = f"当量附加热阻已算出（{fx(req, 2) if req is not None else '超表'} m²·K/W），直接计入墙体总热阻"
        else:
            verdict = f"等效热阻已算出（{fx(req, 2) if req is not None else '超表'} m²·K/W）；填原设计热阻或 K 限值可判定替代性"

    # 步骤文本
    steps: list[str] = []
    n = 0
    if std == STD_JGJ and sum_r is not None:
        n += 1
        steps.append(
            f"墙体总热阻 R₀ = Ri + ΣR + Re = 0.11 + {fx(sum_r, 4)} + 0.04 = {fx(sum_r + R_SURF, 3)} m²·K/W；"
            f"无涂料传热系数 K = 1/{fx(sum_r + R_SURF, 3)} = {fx(k_val, 2)} W/(m²·K)"
        )
    n += 1
    if mode == "composite":
        head = (
            f"含中涂（分块样板合成），整体太阳光反射比 TSR = {fx(tsr_face, 3)} + (1−{fx(tsr_face, 3)})×{tau}×{fx(tsr_mid, 3)}"
            f" = {fx(tsr_total, 4)}；"
        )
    else:
        head = f"单层涂料，太阳光反射比 TSR = {fx(tsr_face, 3)}（检测报告值）；"
    if source == "tsr":
        tail = f"污染后实测 γc = {fx(tsr_poll, 4)}；ρc = 1−γc = {fx(rho_c, 4)}"
    elif source == "rate":
        tail = f"按变化率 γc = {fx(tsr_total, 4)}×(1−{fx(pollution.get('rate_percent'), 1)}%) = {fx(tsr_poll, 4)}；ρc = 1−γc = {fx(rho_c, 4)}"
    else:
        a_txt = "1.0（ρ≥0.5 取 1.0）" if capped else f"11.384×({fx(rho_before * 100, 1)})^−0.6241 = {fx(a_val, 4)}"
        tail = (
            f"按{('DBJ 13-62-2019 附录 H.0.1' if std == STD_FJ else 'JGJ/T 359-2015 附录 B.0.1')}估算："
            f"ρ = 1−{fx(tsr_total, 3)} = {fx(rho_before, 4)}；a = {a_txt}；ρc = ρ·a = {fx(rho_c, 4)}"
        )
    steps.append(head + tail)

    n += 1
    if precalc:
        steps.append("未查表（仅中间量模式，查表按上传的地方标准原文人工取值）")
    elif std == STD_JGJ:
        steps.append(
            f"查表 C.0.{'1' if element == '外墙' else '2'}：{zone}，K={fx(k_val, 2)} 落 {q['k_band'] or '超表'} 档，"
            f"ρc={fx(rho_c, 3)} 落 {q['rho_band']} 档 → Req = {fx(req, 2) if req is not None else '超表'}"
        )
    else:
        steps.append(
            f"查 DBJ 13-62-2019 表 4.1.14（不分墙面与屋面）：ρ′={fx(rho_c, 3)} 落 {q['rho_band']} 档 → "
            f"当量附加热阻 = {fx(req, 2) if req is not None else '超表'}"
        )

    if std == STD_JGJ and k_prime is not None and k_val:
        n += 1
        steps.append(
            f"计入涂料层后各层热阻和 {fx(sum_r, 4)} + {fx(req, 2)} = {fx(sum_r_with_req, 4)}；"
            f"传热系数 K′ = 1/(0.15 + {fx(sum_r_with_req, 4)}) = {fx(k_prime, 2)} W/(m²·K)，"
            f"较无涂料降低 {fx(k_val - k_prime, 2)}（{fx((k_val - k_prime) / k_val * 100, 1)}%，以无涂料 K 为分母）"
        )

    if precalc:
        return {
            "ok": True,
            "mode": "precalc",
            "project": project,
            "standard": std,
            "zone": zone,
            "element": element,
            "coating": {
                "mode": mode, "tsr_face": tsr_face, "tsr_mid": tsr_mid,
                "tau": tau, "tsr_total": round(tsr_total, 6),
            },
            "pollution": {
                "source": source,
                "rate_percent": pollution.get("rate_percent") if source == "rate" else None,
                "tsr_polluted": round(tsr_poll, 6),
                "rho_before": round(rho_before, 6),
                "a": round(a_val, 6) if a_val is not None else None,
                "a_capped": capped,
                "rho_c": round(rho_c, 6),
            },
            "layers": layers_out,
            "wall": {
                "sum_r": round(sum_r, 6) if sum_r is not None else None,
                "r_surf": R_SURF,
                "r0": round(sum_r + R_SURF, 6) if sum_r is not None else None,
                "k": round(k_val, 6) if k_val is not None else None,
            },
            "display": {
                "tsr_total": fx(tsr_total, 4),
                "rho_c": fx(rho_c, 4),
                "sum_r": fx(sum_r, 4),
                "r0": fx(sum_r + R_SURF, 3) if sum_r is not None else "—",
                "k": fx(k_val, 2),
            },
            "steps": steps,
            "warnings": warnings,
            "report": (
                f"{project} 中间量计算\n"
                + ("=" * 46) + "\n"
                + f"整体太阳光反射比 TSR = {fx(tsr_total, 4)}\n"
                + f"污染后反射比 γc = {fx(tsr_poll, 4)}；污染修正后吸收系数 ρc = {fx(rho_c, 4)}\n"
                + (
                    f"墙体 ΣR = {fx(sum_r, 4)}；R₀ = {fx(sum_r + R_SURF, 3)}；无涂料 K = {fx(k_val, 2)} W/(m²·K)\n"
                    if sum_r is not None else "（未提供墙体构造，未算 K）\n"
                )
                + "查表数值请按用户上传的地方标准原文人工取值。"
            ),
        }

    report = build_report(
        project=project, std=std, zone=zone, element=element, mode=mode,
        tsr_face=tsr_face, tsr_mid=tsr_mid, tau=tau, tsr_total=tsr_total,
        source=source, rate_percent=pollution.get("rate_percent"), tsr_poll=tsr_poll,
        rho_before=rho_before, a_val=a_val, capped=capped, rho_c=rho_c,
        layers=layers_out, sum_r=sum_r, k_val=k_val, q=q, req=req,
        sum_r_with_req=sum_r_with_req, k_prime=k_prime,
        ins_name=ins_name, ins_lam=ins_lam, ins_alpha=ins_alpha,
        equiv_mm=equiv_mm, need_mm=need_mm, gap=gap, d_req=d_req, d_k=d_k,
        verdict=verdict, verdict_code=verdict_code,
    )

    return {
        "ok": True,
        "project": project,
        "standard": std,
        "standard_name": STANDARDS[std]["name"],
        "zone": zone,
        "element": element,
        "coating": {
            "mode": mode,
            "tsr_face": tsr_face,
            "tsr_mid": tsr_mid,
            "tau": tau,
            "tsr_total": round(tsr_total, 6),
        },
        "pollution": {
            "source": source,
            "rate_percent": pollution.get("rate_percent") if source == "rate" else None,
            "tsr_polluted": round(tsr_poll, 6),
            "rho_before": round(rho_before, 6),
            "a": round(a_val, 6) if a_val is not None else None,
            "a_capped": capped,
            "rho_c": round(rho_c, 6),
        },
        "layers": layers_out,
        "wall": {
            "sum_r": round(sum_r, 6) if sum_r is not None else None,
            "r_surf": R_SURF,
            "r0": round(sum_r + R_SURF, 6) if sum_r is not None else None,
            "k": round(k_val, 6) if k_val is not None else None,
        },
        "lookup": {
            "k_band": q["k_band"],
            "rho_band": q["rho_band"],
            "req": req,
            "why": q["why"],
        },
        "result": {
            "req": req,
            "sum_r_with_req": round(sum_r_with_req, 6) if sum_r_with_req is not None else None,
            "k_prime": round(k_prime, 6) if k_prime is not None else None,
            "k_drop": round(k_val - k_prime, 6) if (k_val and k_prime) else None,
            "k_drop_pct": round((k_val - k_prime) / k_val * 100, 4) if (k_val and k_prime) else None,
            "equiv_insulation_mm": round(equiv_mm, 2) if equiv_mm is not None else None,
            "gap": round(gap, 4) if gap is not None else None,
            "need_insulation_mm": round(need_mm, 2) if need_mm is not None else None,
        },
        "display": {
            "sum_r": fx(sum_r, 3),
            "k": fx(k_val, 2),
            "rho_c": fx(rho_c, 3),
            "req": fx(req, 2),
            "sum_r_with_req": fx(sum_r_with_req, 3),
            "k_prime": fx(k_prime, 2),
        },
        "verdict": verdict,
        "verdict_code": verdict_code,
        "design": {"req": d_req, "k_limit": d_k},
        "steps": steps,
        "warnings": warnings,
        "report": report,
    }


def build_report(**s) -> str:
    L: list[str] = []
    sep = "=" * 46
    line = "-" * 46
    is_fj = s["std"] == STD_FJ
    L.append(f"{s['project']} 建筑反射隔热涂料{'当量附加热阻' if is_fj else '等效热阻'}计算书")
    L.append(sep)
    L.append(f"计算标准：{s['std']}")
    if not is_fj:
        L.append(f"气候区：{s['zone']}    部位：{s['element']}")
    else:
        L.append(f"计算部位：{s['element']}（表 4.1.14 不分墙面与屋面，本工具按外墙取值）")
    L.append("涂料配置：" + ("反射隔热中涂 + 面漆（复合体系，按分块样板合成估算）" if s["mode"] == "composite" else "单层面漆（不含中涂）"))
    L.append("")

    CN = "一二三四五六七八九十"

    def auth() -> str:
        return CN[sec_no - 1]

    sec_no = 0
    if not is_fj:
        sec_no += 1
        L.append("一、墙体（不含反射隔热涂料层）热工计算")
        L.append(line)
        for lay in s["layers"]:
            L.append(
                f"  {lay['name']}　δ={lay['thickness_mm']:g} mm　λ={lay['lambda']:g}　α={lay['alpha']:g}　R={lay['r']:.4f}"
            )
        L.append(f"内表面换热阻 Ri = 0.11；外表面换热阻 Re = 0.04")
        L.append(f"墙体总热阻 R₀ = Ri + ΣR + Re = 0.11 + {s['sum_r']:.4f} + 0.04 = {s['sum_r'] + R_SURF:.3f} (m²·K)/W")
        L.append(f"无涂料传热系数 K = 1/R₀ = {s['k_val']:.2f} W/(m²·K)")
        L.append("")

    sec_no += 1
    L.append(f"{auth()}、污染修正后太阳辐射吸收系数")
    L.append(line)
    if s["mode"] == "composite":
        L.append(f"面漆 TSR = {s['tsr_face']:.3f}；中涂 TSR = {s['tsr_mid']:.3f}；面漆透射比 τ = {s['tau']}")
        L.append(f"整体太阳光反射比 TSR = {s['tsr_face']:.3f} + (1−{s['tsr_face']:.3f})×{s['tau']}×{s['tsr_mid']:.3f} = {s['tsr_total']:.4f}")
        L.append("（中涂、面漆 TSR 分别取自两块独立样板，本值为合成估算，建议以复合样板实测值替代）")
    else:
        L.append(f"单层涂料太阳光反射比 TSR = {s['tsr_face']:.3f}（检测报告值）")
    if s["source"] == "tsr":
        L.append(f"污染后太阳光反射比 γc = {s['tsr_poll']:.4f}（检测报告实测值）")
    elif s["source"] == "rate":
        L.append(
            f"污染后太阳光反射比 γc = TSR × (1 − 变化率) = {s['tsr_total']:.4f} × (1 − {float(s['rate_percent']):g}%) = {s['tsr_poll']:.4f}"
        )
    else:
        L.append("无污染后实测数据，按" + ("DBJ 13-62-2019 附录 H.0.1" if is_fj else "JGJ/T 359-2015 附录 B.0.1") + " 估算：")
        L.append(f"  污染前吸收系数 ρ = 1 − TSR = 1 − {s['tsr_total']:.3f} = {s['rho_before']:.4f}")
        if s["capped"]:
            L.append("  污染修正系数 a = 1.0（福建规定 ρ≥0.5 时取 1.0）")
        else:
            L.append(f"  污染修正系数 a = 11.384 × (ρ×100)^−0.6241 = {s['a_val']:.4f}")
        L.append(f"  污染后吸收系数 ρc = ρ × a = {s['rho_c']:.4f}（估算值，非实测）")
    L.append(f"污染修正后太阳辐射吸收系数 {'ρ′' if is_fj else 'ρc'} = {s['rho_c']:.4f}")
    L.append("")

    sec_no += 1
    L.append(f"{auth()}、{'查表确定当量附加热阻' if is_fj else '查表确定等效热阻'}")
    L.append(line)
    if is_fj:
        L.append("依据 DBJ 13-62-2019 表 4.1.14（不分墙面与屋面，仅按 ρ′ 取值）")
        L.append(f"污染修正后太阳辐射吸收系数 ρ′ = {s['rho_c']:.3f}，落在 {s['q']['rho_band']} 区间。")
    else:
        L.append(f"依据 JGJ/T 359-2015 表 C.0.{'1' if s['element'] == '外墙' else '2'}")
        L.append(f"K = {s['k_val']:.2f} W/(m²·K)，落在 {s['q']['k_band'] or '超表'} 区间；ρc = {s['rho_c']:.3f}，落在 {s['q']['rho_band']} 区间。")
    if s["req"] is not None:
        L.append(f"{'当量附加热阻' if is_fj else '等效热阻 Req'} = {s['req']:.2f} (m²·K)/W")
    else:
        L.append(f"查表结果：{s['q']['rho_band']}（{s['q']['why'] or '超表'}）")
    L.append("")

    if not is_fj and s["k_prime"] is not None:
        sec_no += 1
        L.append(f"{auth()}、计入等效热阻后的传热系数")
        L.append(line)
        L.append(f"各层热阻和（包含涂料层）ΣR′ = ΣR + Req = {s['sum_r']:.4f} + {s['req']:.2f} = {s['sum_r_with_req']:.4f} (m²·K)/W")
        L.append(f"传热系数 K′ = 1/(Ri + Re + ΣR′) = 1/(0.15 + {s['sum_r_with_req']:.4f}) = {s['k_prime']:.2f} W/(m²·K)")
        L.append(f"较无涂料状态降低 {s['k_val'] - s['k_prime']:.2f} W/(m²·K)，降幅 {(s['k_val'] - s['k_prime']) / s['k_val'] * 100:.1f}%（以无涂料 K 为分母）。")
        L.append("")

    if s["req"] is not None and s["equiv_mm"] is not None:
        sec_no += 1
        L.append(f"{auth()}、可替代保温层厚度")
        L.append(line)
        L.append(
            f"δ = Req·λ·α = {s['req']:.2f}×{s['ins_lam']:g}×{s['ins_alpha']:g} = {s['equiv_mm']:.1f} mm"
            + (f"（{s['ins_name']}）" if s["ins_name"] else "")
        )
        L.append("")

    sec_no += 1
    L.append(f"{auth()}、结论")
    L.append(line)
    L.append(s["verdict"] + "。")
    L.append("")
    L.append("说明：本计算为方案阶段简单估算，依据规定性指标法取等效热阻；")
    L.append("      等效热阻与太阳辐射吸收系数不得重复计算。正式报审须由设计院按完整模型复核。")
    return "\n".join(L)


def _configure_streams() -> None:
    """把标准流固定为 UTF-8。

    Windows 默认代码页（cp936/gbk 等）输出 m²、·、中文时会抛
    UnicodeEncodeError；某些宿主也不注入 PYTHONUTF8。这里统一改写，
    失败（旧解释器/流被替换）时静默跳过。
    """
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except Exception:
            pass


def main(argv=None) -> int:
    _configure_streams()
    parser = argparse.ArgumentParser(description="反射隔热涂料等效热阻计算（JSON 输入 / JSON 输出）")
    parser.add_argument("--input", help="输入 JSON 文件路径；不给则由 --json 或 stdin 提供")
    parser.add_argument("--json", dest="json_inline", help="直接给一段 JSON 字符串（避免 shell 管道与引号转义问题）")
    parser.add_argument("--list-standards", action="store_true", help="列出内置标准")
    parser.add_argument("--list-materials", action="store_true", help="列出内置材料库")
    args = parser.parse_args(argv)

    if args.list_standards:
        print(json.dumps({"standards": [
            {"id": k, "name": v["name"], "scope": v["scope"], "elements": v["elements"]}
            for k, v in STANDARDS.items()
        ]}, ensure_ascii=False, indent=2))
        return 0
    if args.list_materials:
        print(json.dumps({"materials": [
            {"name": k, "lambda": v[0], "alpha": v[1]} for k, v in MATERIALS.items()
        ]}, ensure_ascii=False, indent=2))
        return 0

    if args.json_inline:
        raw = args.json_inline
    elif args.input:
        try:
            with open(args.input, "r", encoding="utf-8-sig") as fh:
                raw = fh.read()
        except OSError as exc:
            print(json.dumps({"ok": False, "error": {"code": "input_read_error", "message": str(exc)}}, ensure_ascii=False))
            return 1
        except UnicodeDecodeError:
            print(json.dumps({"ok": False, "error": {"code": "input_read_error", "message": "输入文件不是 UTF-8 编码，请另存为 UTF-8 后重试"}}, ensure_ascii=False))
            return 1
    else:
        try:
            raw = sys.stdin.read()
        except UnicodeDecodeError:
            print(json.dumps({"ok": False, "error": {"code": "input_read_error", "message": "标准输入不是 UTF-8 编码，请改用 --input 或 --json 传入"}}, ensure_ascii=False))
            return 1
    if not raw.strip():
        print(json.dumps({"ok": False, "error": {"code": "input_empty", "message": "没有收到输入 JSON"}}, ensure_ascii=False))
        return 1
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(json.dumps({"ok": False, "error": {"code": "json_invalid", "message": str(exc)}}, ensure_ascii=False))
        return 1
    if not isinstance(payload, dict):
        print(json.dumps({"ok": False, "error": {"code": "json_invalid", "message": "顶层必须是 JSON 对象"}}, ensure_ascii=False))
        return 1

    try:
        result = calculate(payload)
    except CalcError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
