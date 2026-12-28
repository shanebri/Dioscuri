"""Build just the converter pin tests against the release RTL in a fresh directory."""

from pathlib import Path
import tempfile
from xml.etree import ElementTree

from cocotb_tools.runner import get_runner


def main():
    root = Path(__file__).resolve().parents[1]
    test = root / "test"
    (test / "output").mkdir(exist_ok=True)
    build = Path(tempfile.mkdtemp(prefix="pio_convert_rtl.", dir=test / "output"))
    print(f"RTL artifacts in {build}", flush=True)
    source_list = (root / "info.yaml").read_text().split("  source_files:\n", 1)[1]
    sources = []
    for line in source_list.splitlines():
        if not line.startswith("    - "):
            break
        sources.append(root / "src" / line.split('"')[1])
    assert sources
    runner = get_runner("icarus")
    runner.build(
        sources=[*sources, test / "tb.v"],
        hdl_toplevel="tb",
        build_dir=build,
        build_args=["-Wall", "-Wno-timescale"],
        timescale=("1ns", "1ps"),
        defines={"COCOTB_RUNNER": 1, "IMEM64_RTL": 1, "ENGINE_LINK_RTL": 1},
        always=True,
    )
    results = runner.test(
        hdl_toplevel="tb",
        test_module="test_pio_convert_rtl",
        test_dir=test,
        results_xml=build / "results.xml",
        extra_env={"PIO_IMEM_ADDR_W": "6", "PIO_CONVERT_RTL": "1"},
    )
    report = ElementTree.parse(results)
    assert len(report.findall(".//testcase")) == 12, "expected all twelve converter cases"
    for tag in ("skipped", "failure", "error"):
        assert not report.findall(".//" + tag), f"RTL {tag}, see {results}"


if __name__ == "__main__":
    main()
