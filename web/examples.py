"""Built-in examples: programs from raspberrypi/pico-examples (BSD-3-Clause), unmodified.

settings are what the host code would choose: pins, frame size and bit rate.
"""

EXAMPLES = [
    dict(id="ws2812", title="WS2812 LED strip", file="ws2812.pio", program="ws2812",
         note="Three colours for a NeoPixel strip, 800 kbit/s.",
         settings=dict(params=dict(rgbw=False), sm_hz=8_000_000, tolerance_ppm=50_000),
         stim=dict(tx="0xFF400000, 0x20C0FF00, 0x8000FF00", ticks=1500)),
    dict(id="uart", title="UART transmit", file="uart_tx.pio", program="uart_tx",
         note="Sends text at 115,200 baud.",
         settings=dict(sm_hz=921_600, tolerance_ppm=10_000), stim=dict(tx="'Dioscuri'", ticks=1000)),
    dict(id="spi", title="SPI mode 1", file="spi.pio", program="spi_cpha1",
         note="Sends and receives at once. The RX row shows the words each chip reads back.",
         settings=dict(params=dict(n_bits=8, cpol=False, cpha=True)), stim=dict(tx="'Dioscuri'", inputs="random")),
    dict(id="hub75", title="HUB75 LED panel rows", file="hub75.pio", program="hub75_row",
         note="Side-sets two pins. Dioscuri has one side-set pin, so the converter rewrote it: 3 words became 9.",
         settings=dict(params=dict(row_base_pin=2, n_row_pins=5, latch_base_pin=7)),
         stim=dict(tx="0x121, 0x202, 0x0C3, 0x184", ticks=800)),
    dict(id="quadrature", title="Quadrature encoder", file="quadrature_encoder.pio", program="quadrature_encoder",
         note="Counts a turning knob. Input only: watch the RX words.", settings=dict(max_step=None),
         stim=dict(inputs="square", period=23, ticks=1500)),
    dict(id="manchester", title="Manchester transmit", file="manchester_encoding.pio", program="manchester_tx",
         note="Clock and data on one wire.", settings={}, stim=dict(tx="'Dioscuri'", ticks=1000)),
    dict(id="apa102", title="APA102 LED strip", file="apa102.pio", program="apa102_mini",
         note="Clocked LED data on two wires.", settings={},
         stim=dict(tx="0, 0xFF0000FF, 0xEF00FF00, 0xE7FF8000", ticks=800)),
    dict(id="spi-cs", title="SPI with chip select", file="spi.pio", program="spi_cpha0_cs",
         note="A real mismatch. The program tests whether its shift register is empty, and the two chips refill it "
              "at different moments.",
         settings=dict(entry=8, params=dict(n_bits=8, cpol=False, cpha=False)), stim=dict(tx="'Dioscuri'", ticks=600)),
]  # fmt: skip
for _e in EXAMPLES:
    _e["settings"] = {k: v for k, v in _e["settings"].items() if v is not None}
