"""Generate an MIT-licensed STM32F411 Black Pill demo Gerber ZIP + CubeMX .ioc.

The generated board (53.0 x 21.0 mm, 2-layer) intentionally contains realistic
Crosstalk, SI, PI, and EMI return-path scenarios so anyone cloning the repo
can immediately test all 4 noise engines and ngspice simulation.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent
ZIP_PATH = OUT_DIR / "blackpill_stm32f411_demo_gerber.zip"
IOC_PATH = OUT_DIR / "blackpill_stm32f411_demo.ioc"

MM_TO_MIL = 1.0 / 0.0254
SCALE = 100_000  # FSLAX45Y45 in mm


def _fmt(val_mm: float) -> int:
    return int(round(val_mm * SCALE))


def _gerber_header(layer_name: str, apertures: dict[int, str]) -> list[str]:
    lines = [
        f"G04 Layer: {layer_name}*",
        "G04 Generated synthetic STM32F411 Black Pill demo*",
        "G04 Dimensions in millimeters*",
        "%FSLAX45Y45*%",
        "%MOMM*%",
    ]
    for code, spec in apertures.items():
        lines.append(f"%ADD{code}{spec}*%")
    lines.append("G75*")
    return lines


def _poly_region(pts: list[tuple[float, float]]) -> list[str]:
    lines = ["G36*"]
    x0, y0 = pts[0]
    lines.append(f"G01X{_fmt(x0)}Y{_fmt(y0)}D02*")
    for x, y in pts[1:]:
        lines.append(f"G01X{_fmt(x)}Y{_fmt(y)}D01*")
    lines.append(f"G01X{_fmt(x0)}Y{_fmt(y0)}D01*")
    lines.append("G37*")
    return lines


def _polyline_track(ap_code: int, pts: list[tuple[float, float]]) -> list[str]:
    lines = [f"G54D{ap_code}*"]
    x0, y0 = pts[0]
    lines.append(f"G01X{_fmt(x0)}Y{_fmt(y0)}D02*")
    for x, y in pts[1:]:
        lines.append(f"G01X{_fmt(x)}Y{_fmt(y)}D01*")
    return lines


def build_gerber_zip() -> None:
    # Board outline: 53.0 x 21.0 mm (STM32F411 Black Pill form factor)
    W, H = 53.0, 21.0
    outline_pts = [(0.0, 0.0), (W, 0.0), (W, H), (0.0, H), (0.0, 0.0)]

    # Apertures
    apertures = {
        10: "C,0.20000",  # fine signal trace
        11: "C,0.25000",  # standard trace
        12: "C,0.40000",  # power/PWM trace
        13: "C,0.60000",  # heavy switching/power trace
    }

    # --- Top layer tracks ---
    top_tracks: list[tuple[int, list[tuple[float, float]]]] = [
        # Crosstalk Pair 1: PA8 (PWM_MOTOR, 50 kHz) closely parallel to PA0 (ADC_CURRENT)
        (11, [(26.5, 14.0), (30.0, 16.5), (44.0, 16.5), (48.0, 16.5)]),  # PA8
        (10, [(26.5, 13.5), (30.0, 16.05), (44.0, 16.05), (48.0, 15.0)]),  # PA0 (0.225 mm gap!)
        # Crosstalk Pair 2: PA5 (SPI1_SCK, 25 MHz) closely parallel to PA1 (ADC_TEMP)
        (10, [(26.5, 10.5), (29.0, 7.2), (43.0, 7.2), (47.5, 7.2)]),  # PA5
        (10, [(26.5, 10.0), (29.0, 6.78), (41.0, 6.78), (47.5, 5.2)]),  # PA1 (0.22 mm gap!)
        # SI: SPI1 bus (PA5 already above, PA6 & PA7 with > 8 mm length skew & serpentine)
        (10, [(26.5, 9.5), (31.0, 8.2), (35.0, 8.2)]),  # PA6 (~8.8 mm short)
        (10, [(26.5, 9.0), (31.0, 5.5), (38.0, 5.5), (41.0, 4.0), (47.5, 4.0)]),  # PA7 (longer)
        # SI: USB_OTG_FS (PA11 DM, PA12 DP) with intentional length skew
        (10, [(23.0, 10.2), (14.0, 10.2), (6.5, 10.2)]),  # PA11 (straight, ~16.5 mm)
        (10, [(23.0, 11.2), (19.0, 13.8), (12.0, 13.8), (9.0, 11.2), (6.5, 11.2)]),  # PA12 (skewed!)
        # I2C1 (PB6 SCL, PB7 SDA)
        (10, [(25.0, 14.5), (25.0, 18.2), (36.0, 18.2)]),  # PB6
        (10, [(24.2, 14.5), (24.2, 18.8), (36.0, 18.8)]),  # PB7
        # USART1 (PA9 TX, PA10 RX)
        (10, [(23.0, 13.2), (15.0, 17.5), (12.0, 17.5)]),  # PA9
        (10, [(23.0, 12.6), (15.0, 16.9), (12.0, 16.9)]),  # PA10
        # PI: Buck switching node SW_BK very close (0.4 mm) to sensitive FB_BK
        (13, [(11.0, 4.5), (16.5, 4.5), (18.0, 3.5)]),  # SW_BK
        (10, [(11.0, 3.65), (16.5, 3.65), (18.0, 2.4)]),  # FB_BK
        # PI: 3V3 rail from buck to MCU (U1) and far decap C4 (~8 mm away)
        (12, [(18.5, 6.2), (22.8, 7.6), (25.5, 8.0)]),  # 3V3
        (12, [(14.0, 7.0), (18.5, 6.2)]),  # 3V3 branch to C4
        # 5V USB rail
        (12, [(6.5, 8.5), (10.5, 6.0), (11.0, 4.9)]),  # 5V_U
    ]

    # --- Bottom layer tracks (via hops to create realistic 2-layer routing & skew) ---
    bottom_tracks: list[tuple[int, list[tuple[float, float]]]] = [
        (10, [(35.0, 8.2), (38.0, 9.6), (47.5, 9.6)]),  # PA6 via continuation
        (10, [(43.0, 7.2), (43.0, 11.8), (47.5, 11.8)]),  # PA5 branch via
        (12, [(4.0, 10.5), (18.0, 10.5)]),  # 3V3 stitch
    ]

    # --- Copper pours ---
    # Split bottom GND pour leaving a gap around x=33..39 under PA5/PA8 (EMI return-path defect!)
    top_pours = [
        ("GND", [(1.5, 1.5), (18.0, 1.5), (18.0, 5.5), (1.5, 5.5)]),
        ("AGND", [(44.5, 1.5), (51.5, 1.5), (51.5, 8.5), (44.5, 8.5)]),
    ]
    bottom_pours = [
        ("GND", [(1.0, 1.0), (32.5, 1.0), (32.5, 20.0), (1.0, 20.0)]),
        ("GND", [(39.5, 1.0), (52.0, 1.0), (52.0, 20.0), (39.5, 20.0)]),
    ]

    # --- Vias ---
    vias = [
        (35.0, 8.2, 0.3),  # PA6 top->bottom
        (43.0, 7.2, 0.3),  # PA5 top->bottom
        (47.5, 9.6, 0.3),  # PA6 header transition
        (12.0, 1.8, 0.3),  # GND stitching
        (20.0, 19.2, 0.3),  # GND stitching
        (28.0, 1.8, 0.3),  # GND stitching
        (42.0, 19.2, 0.3),  # GND stitching
        (48.0, 2.0, 0.3),  # GND stitching
        (50.0, 18.8, 0.3),  # GND stitching
    ]

    # --- Components & FlyingProbeTesting.json pads (mil units to match EasyEDA Pro) ---
    components = [
        ("U1", "T", 25.0, 11.2, 0),
        ("U2", "T", 11.0, 4.5, 0),
        ("J1", "T", 3.5, 10.5, 0),
        ("J2", "T", 48.0, 10.5, 0),
        ("J3", "T", 26.5, 18.5, 90),
        ("C1", "T", 8.5, 6.2, 0),
        ("C2", "T", 18.5, 3.0, 90),
        ("C3", "T", 46.5, 5.0, 0),
        ("C4", "T", 14.0, 7.0, 0),  # Intentionally ~11.5 mm away from U1 3V3 pin!
        ("R1", "T", 14.5, 3.65, 0),
        ("R2", "T", 28.0, 18.2, 0),
    ]

    pins = [
        # U1 (STM32F411CEU6)
        ("U1_PA8", 26.5, 14.0, "T", "PA8"),
        ("U1_PA0", 26.5, 13.5, "T", "PA0"),
        ("U1_PA5", 26.5, 10.5, "T", "PA5"),
        ("U1_PA1", 26.5, 10.0, "T", "PA1"),
        ("U1_PA6", 26.5, 9.5, "T", "PA6"),
        ("U1_PA7", 26.5, 9.0, "T", "PA7"),
        ("U1_PA11", 23.0, 10.2, "T", "PA11"),
        ("U1_PA12", 23.0, 11.2, "T", "PA12"),
        ("U1_PB6", 25.0, 14.5, "T", "PB6"),
        ("U1_PB7", 24.2, 14.5, "T", "PB7"),
        ("U1_PA9", 23.0, 13.2, "T", "PA9"),
        ("U1_PA10", 23.0, 12.6, "T", "PA10"),
        ("U1_VDD", 25.5, 8.0, "T", "3V3"),
        ("U1_VSS", 22.5, 8.0, "T", "GND"),
        # U2 (Buck regulator)
        ("U2_VIN", 11.0, 4.9, "T", "5V_U"),
        ("U2_SW", 11.0, 4.5, "T", "SW_BK"),
        ("U2_FB", 11.0, 3.65, "T", "FB_BK"),
        ("U2_GND", 10.0, 3.0, "T", "GND"),
        # J1 (USB-C)
        ("J1_DM", 6.5, 10.2, "T", "PA11"),
        ("J1_DP", 6.5, 11.2, "T", "PA12"),
        ("J1_VBUS", 6.5, 8.5, "T", "5V_U"),
        ("J1_GND", 6.5, 12.5, "T", "GND"),
        # J2 (Header)
        ("J2_PA8", 48.0, 16.5, "T", "PA8"),
        ("J2_PA0", 48.0, 15.0, "T", "PA0"),
        ("J2_PA5", 47.5, 7.2, "T", "PA5"),
        ("J2_PA1", 47.5, 5.2, "T", "PA1"),
        ("J2_PA6", 47.5, 9.6, "T", "PA6"),
        ("J2_PA7", 47.5, 4.0, "T", "PA7"),
        # Decoupling caps (C4 is the 3V3 cap placed far from U1_VDD)
        ("C1_1", 8.5, 6.2, "T", "5V_U"),
        ("C1_2", 8.5, 5.0, "T", "GND"),
        ("C2_1", 18.5, 3.5, "T", "SW_BK"),
        ("C2_2", 18.5, 2.4, "T", "FB_BK"),
        ("C3_1", 46.5, 5.0, "T", "AGND"),
        ("C3_2", 46.5, 3.8, "T", "PA7"),
        ("C4_1", 14.0, 7.0, "T", "3V3"),
        ("C4_2", 14.0, 5.8, "T", "GND"),
        # Additional GND/AGND pads so copper pours get labeled properly
        ("GND_1", 20.0, 19.0, "B", "GND"),
        ("GND_2", 45.0, 19.0, "B", "GND"),
        ("GND_3", 5.0, 2.5, "T", "GND"),
        ("AGND_1", 48.0, 2.5, "T", "AGND"),
    ]

    # Build GTL
    gtl = _gerber_header("TopLayer", apertures)
    gtl.append("G04 Copper Start*")
    for _, pts in top_pours:
        gtl.extend(_poly_region(pts))
    gtl.append("G04 Copper End*")
    gtl.append("G04 Track Start*")
    for ap, pts in top_tracks:
        gtl.extend(_polyline_track(ap, pts))
    gtl.append("G04 Track End*")
    gtl.append("M02*")

    # Build GBL
    gbl = _gerber_header("BottomLayer", apertures)
    gbl.append("G04 Copper Start*")
    for _, pts in bottom_pours:
        gbl.extend(_poly_region(pts))
    gbl.append("G04 Copper End*")
    gbl.append("G04 Track Start*")
    for ap, pts in bottom_tracks:
        gbl.extend(_polyline_track(ap, pts))
    gbl.append("G04 Track End*")
    gbl.append("M02*")

    # Build GKO
    gko = _gerber_header("BoardOutlineLayer", {10: "C,0.15000"})
    gko.extend(_polyline_track(10, outline_pts))
    gko.append("M02*")

    # Build DRL (Excellon metric)
    drl = [
        ";TYPE=PLATED",
        ";Layer: PTH_Through_Via",
        "M48",
        "METRIC,LZ,0000.00000",
        "T01C0.30000",
        "%",
        "G05",
        "G90",
        "T01",
    ]
    for vx, vy, _ in vias:
        drl.append(f"X{vx:.5f}Y{vy:.5f}")
    drl.append("M30")

    # Build FlyingProbeTesting.json
    fp_data = {
        "lengthUnit": "mil",
        "remark": ["Synthetic STM32F411 Black Pill demo board (MIT License)"],
        "components": {
            "fields": ["COMPONENT_NO", "COMPONENT_NAME", "LAYER", "X_COORDINATE", "Y_COORDINATE", "ANGLE"],
            "rows": [
                [i + 1, name, layer, round(x * MM_TO_MIL, 4), round(y * MM_TO_MIL, 4), angle]
                for i, (name, layer, x, y, angle) in enumerate(components)
            ],
        },
        "pins": {
            "fields": [
                "PIN_NO",
                "PIN_NAME",
                "PIN_X",
                "PIN_Y",
                "LAYER",
                "PIN_TYPE",
                "NET_NAME",
                "NET_TYPE",
                "PAD_SHAPE",
                "PAD_SIZEX",
                "PAD_SIZEY",
                "HOLE_SIZE",
                "HOLE_LEN",
                "PAD_ANGLE",
            ],
            "rows": [
                [
                    i + 1,
                    pname,
                    round(x * MM_TO_MIL, 4),
                    round(y * MM_TO_MIL, 4),
                    layer,
                    "SMD",
                    net,
                    "GND" if net in ("GND", "AGND") else "",
                    "R",
                    20.0,
                    20.0,
                    0,
                    0,
                    0,
                ]
                for i, (pname, x, y, layer, net) in enumerate(pins)
            ],
        },
    }

    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Gerber_TopLayer.GTL", "\n".join(gtl) + "\n")
        zf.writestr("Gerber_BottomLayer.GBL", "\n".join(gbl) + "\n")
        zf.writestr("Gerber_BoardOutlineLayer.GKO", "\n".join(gko) + "\n")
        zf.writestr("Drill_PTH_Through_Via.DRL", "\n".join(drl) + "\n")
        zf.writestr("FlyingProbeTesting.json", json.dumps(fp_data, indent=2) + "\n")


def build_ioc() -> None:
    ioc = """#MicroXplorer Configuration settings - do not modify
#Synthetic STM32F411CEU6 Black Pill Demo (MIT License)
Mcu.CPN=STM32F411CEU6
Mcu.Family=STM32F4
Mcu.Name=STM32F411CEUx
Mcu.Package=UFQFPN48
RCC.SYSCLKFreq_VALUE=100000000
RCC.HCLKFreq_Value=100000000
RCC.APB1Freq_Value=50000000
RCC.APB2Freq_Value=100000000
RCC.Tim1OutputFreq_Value=100000000
RCC.Tim2OutputFreq_Value=100000000
RCC.ADCFreq_Value=25000000
RCC.USBFreq_Value=48000000
TIM1.Prescaler=0
TIM1.Period=2000-1
SPI1.CalculateBaudRate=25.0 MBits/s
PA0.GPIO_Label=ADC_CURRENT
PA0.Signal=ADC1_IN0
PA1.GPIO_Label=ADC_TEMP
PA1.Signal=ADC1_IN1
PA5.GPIO_Label=SPI1_SCK
PA5.GPIO_Speed=GPIO_SPEED_FREQ_HIGH
PA5.Signal=SPI1_SCK
PA6.GPIO_Label=SPI1_MISO
PA6.GPIO_Speed=GPIO_SPEED_FREQ_HIGH
PA6.Signal=SPI1_MISO
PA7.GPIO_Label=SPI1_MOSI
PA7.GPIO_Speed=GPIO_SPEED_FREQ_HIGH
PA7.Signal=SPI1_MOSI
PA8.GPIO_Label=PWM_MOTOR
PA8.GPIO_Speed=GPIO_SPEED_FREQ_VERY_HIGH
PA8.Signal=TIM1_CH1
PA9.GPIO_Label=DBG_TX
PA9.Signal=USART1_TX
PA10.GPIO_Label=DBG_RX
PA10.Signal=USART1_RX
PA11.GPIO_Label=USB_DM
PA11.Signal=USB_OTG_FS_DM
PA12.GPIO_Label=USB_DP
PA12.Signal=USB_OTG_FS_DP
PB6.GPIO_Label=I2C1_SCL
PB6.Signal=I2C1_SCL
PB7.GPIO_Label=I2C1_SDA
PB7.Signal=I2C1_SDA
"""
    IOC_PATH.write_text(ioc, encoding="utf-8")


if __name__ == "__main__":
    build_gerber_zip()
    build_ioc()
    print(f"Generated: {ZIP_PATH}")
    print(f"Generated: {IOC_PATH}")
