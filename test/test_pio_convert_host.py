"""Synthetic host programs only. Nothing here compiles or executes C."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.pio_convert import convert, convert_file


PIO = ".program port\nin pins, 1\n"
DEFAULT = "pio_sm_config c = port_program_get_default_config(off);"
BIND = "sm_config_set_in_pins(&c, pin);"
INIT = "pio_sm_init(pio, sm, off, &c);"
ENABLE = "pio_sm_set_enabled(pio, sm, true);"


def setup(before=BIND, after="", *, args="uint pin", name="start", prefix="", enable=ENABLE):
    return f"void {name}({args}) {{ {prefix} {DEFAULT} {before} {INIT} {after} {enable} }}"


def read(c, *, source=PIO, assign=False, **config):
    files = {"driver.cpp": c} if isinstance(c, str) else c
    return convert(source, {"port": config}, host=files, assign_pins=assign)[0].report


class Host(unittest.TestCase):
    def ok(self, c, expected=2, **options):
        r = read(c, **options)
        self.assertIn(r["verdict"], ("unchanged", "converted"), r)
        if expected is not None:
            self.assertEqual(r["config"]["in_base"], expected)
        return r

    def refuse(self, c, **options):
        r = read(c, **options)
        self.assertIn(r["verdict"], ("needs_edits", "cannot_run"), r)
        self.assertFalse(r["firmware"])
        return r

    def test_discovery_and_source_order(self):
        driver = '#define ARGS (uint pin)\nextern "C" {\n' + setup().replace("(uint pin)", " ARGS") + "\n}"
        caller = "struct Port { Port(int n) : io(n), more{7} { start(io); } };"
        files = {"b.cpp": caller, "a.h": driver}
        r = self.ok(files, params={"n": 2})
        self.assertEqual(r, read(dict(reversed(list(files.items()))), params={"n": 2}))
        self.assertEqual(r["field_sources"]["in_base"], {"file": "a.h", "line": 3})
        self.assertEqual(r["candidate_inits"][0]["caller"], "Port")
        self.ok(setup(name="__no_inline_not_in_flash_func(start)") + " void main(){start(2);}")
        self.ok("void Port::" + setup()[5:], params={"pin": 2})
        self.refuse(driver + " void f(){start(2,4);}")

    def test_helpers_objects_and_scope_mutations(self):
        helper = "void bind(pio_sm_config *c, int pin) { sm_config_set_in_pins(c,pin); }"
        caller = "void caller() { int base=2; start(base); base=9; }"
        src = {"a.h": helper, "d.c": setup("bind(&c,pin);") + caller}
        self.ok(src)
        self.ok(helper + setup("pio_sm_config d=c; bind(&d,7); bind(&c,2);"))
        self.refuse(helper + setup("pio_sm_config d=c; bind(&d,2);"))
        self.refuse(setup(BIND.replace("pin);", "base);")) + " void other(){int base=2;}")
        self.ok(setup(prefix="int base=2;", before=BIND.replace("pin);", "base);") + "base=6;"))
        self.ok(
            "pio_sm_config build(int x){"
            + DEFAULT
            + "bind(&c,x);return c;}"
            + helper
            + setup("").replace(DEFAULT, "pio_sm_config c=build(2);")
        )
        self.ok(
            "pio_sm_config shared; void fill(){shared=port_program_get_default_config(off);sm_config_set_in_pins(&shared,2);}"
            + "void start(){fill();pio_sm_init(pio,sm,off,&shared);}"
        )
        self.ok(
            "void make(Port *p){p->cfg=port_program_get_default_config(off);sm_config_set_in_pins(&p->cfg,2);}"
            + "void start(Port *p){pio_sm_init(pio,sm,off,&p->cfg);}"
        )
        self.refuse(
            "void make(Other *p){p->cfg=port_program_get_default_config(off);sm_config_set_in_pins(&p->cfg,2);}"
            + "void start(Port *p){pio_sm_init(pio,sm,off,&p->cfg);}"
        )

    def test_program_and_initializer_mutations(self):
        bind = BIND.replace("pin);", "2);")
        other = setup(bind.replace("2", "7"), name="other").replace("port_program", "b_program")
        self.ok(other + setup(bind), source=PIO + ".program b\nnop\n")
        self.refuse(other + setup(""), source=PIO + ".program b\nnop\n")
        two = setup() + " void x(){start(2);} void y(){start(4);}"
        self.assertEqual(len(self.refuse(two)["candidate_inits"]), 2)
        self.ok(two, init="x")
        self.refuse(two, init="z")
        self.ok(two.replace("start(4)", "start(2)"))
        self.refuse(setup(bind, INIT))
        self.refuse(setup(bind) + "void x(){start(2);start(3);}")
        self.refuse(setup(bind) + setup(bind.replace("2", "6"), name="other"))
        self.ok(setup(bind) + setup(bind.replace("2", "6"), name="other"), init="start")

    def test_if_ternary_and_error(self):
        src = setup("if(pin) sm_config_set_in_pins(&c,pin?2:9); else sm_config_set_in_pins(&c,5);")
        self.ok(src, params={"pin": 1})
        self.ok(src, 5, params={"pin": 0})
        self.refuse(src)
        self.refuse(setup("sm_config_set_in_pins(&c,pin ? 2 : 3);"))
        self.ok(setup('if(flag){printf("ok");} ' + BIND), params={"pin": 2})
        self.refuse(setup("if(flag) sm_config_set_in_shift(&c,true,true,4);" + BIND), params={"pin": 2})
        r = self.ok(setup(prefix="if(bad) return -1;"), params={"pin": 2})
        self.assertTrue(r["assumptions"])
        self.refuse(setup(after="if(bad)return -1;"), params={"pin": 2})
        for choice in (
            "if(sel)c=port_program_get_default_config(off);else c=b_program_get_default_config(off);",
            "c=sel ? port_program_get_default_config(off) : b_program_get_default_config(off);",
        ):
            src = setup().replace(DEFAULT, "pio_sm_config c;" + choice)
            r = self.ok(src, params={"pin": 2})
            self.assertTrue(r["assumptions"])
            self.refuse(
                src.replace("b_program", "port_program").replace(BIND, "if(sel)" + BIND), params={"pin": 2}
            )

    def test_loops_and_bounds(self):
        surround = "void start(){for(int i=0;i<counts;i++){" + DEFAULT + BIND + INIT + ENABLE + "}}"
        self.assertTrue(self.ok(surround, params={"pin": 2})["assumptions"])
        self.refuse(surround.replace("pin);", "i);"))
        bounded = setup(
            before=BIND + "sm_config_set_out_pins(&c,6,2);",
            after="for(int i=0;i<2;i++)pio_sm_set_consecutive_pindirs(pio,sm,i+6,1,true);",
        )
        self.assertEqual(
            self.ok(bounded, source=PIO + "out pins,2\n", params={"pin": 2})["config"]["initial_dirs"], 192
        )
        self.refuse(bounded.replace("i<2", "i<bound"), params={"pin": 2})
        self.refuse(bounded.replace("i<2", "i<3000000"), params={"pin": 2})
        self.refuse("void helper(){helper();}" + setup(after="helper();"), params={"pin": 2})
        self.refuse("(" * 90 + setup() + ")" * 90, params={"pin": 2})

    def test_preprocessor_mutation_and_lexing(self):
        for directive in ("ifdef FLAG", "if defined(FLAG)"):
            src = setup(
                "\n#"
                + directive
                + "\nsm_config_set_in_pins(&c,6);\n#else\nsm_config_set_in_pins(&c,2);\n#endif\n"
            )
            self.assertTrue(self.ok(src)["assumptions"])
            self.ok("#define FLAG 1\n" + src, 6)
            self.refuse(src.replace("FLAG", "PICO_SDK_VERSION_MAJOR"))
            self.refuse(src.replace("FLAG", "__arm__"))
        c = "#define PORT 2\n" + setup("sm_config_set_in_pins(&c,PORT);")
        self.ok(c + "\n#undef PORT\n#define PORT 6\n")
        self.ok(c.replace("pio_sm_config", "\n#undef PORT\n#define PORT 9\npio_sm_config"), 9)
        self.refuse(setup("sm_config_set_in_pins(&c,PORT);") + "\n#define PORT 2\n")
        for fake in ("/* " + BIND + " */", "// " + BIND + "\n", 'printf("' + BIND + '");'):
            self.refuse(setup(fake), params={"pin": 2})
            self.ok(setup(fake + BIND), params={"pin": 2})

    def test_unknowns_and_verbatim_params(self):
        for text in ("pins.left", "ptr->input", "board[i]", "gpio_get(pin)", "get_pin(2, 3)"):
            src = setup("sm_config_set_in_pins(&c," + text + ");")
            self.assertIn(text, self.refuse(src)["missing_params"])
            self.ok(src, params={text: 2})
        self.refuse(setup("sm_config_set_in_pins(&c, gpio_get(pin));"), assign=True)
        src = setup("sm_config_set_out_pins(&c, 0, 2);" + BIND + "sm_config_set_jmp_pin(&c,other);")
        r = self.ok(src, 3, assign=True)
        self.assertEqual(sorted(a["gpio"] for a in r["assumptions"]), [2, 3])
        self.refuse(setup(BIND + "sm_config_set_in_shift(&c,true,true,pin);"), assign=True)
        self.refuse(setup(BIND + "sm_config_set_out_pins(&c,2,count);"), assign=True)
        self.refuse(setup(BIND + "sm_config_set_clkdiv(&c,pin);"), assign=True)

    def test_harmless_calls_and_direct_writes(self):
        calls = [
            "dma_channel_claim(2)",
            "irq_set_enabled(1,true)",
            "gpio_pull_up(pin)",
            "pio_gpio_init(pio,pin)",
            "gpio_set_function(pin,0)",
            "sleep_us(10)",
            'printf("log")',
            "clock_get_hz(clk_sys)",
        ]
        self.ok(setup(";".join(calls) + ";" + BIND), params={"pin": 2})
        for bad in (
            "unknown()",
            "uint value=unknown()",
            "pio->sm[sm].clkdiv=25",
            "pio->instr_mem[1]=0",
            "pio->sm[sm].shiftctrl |= 2",
            "hw_set_bits(&pio->sm[sm].pinctrl,1)",
            "dma_unknown()",
            "irq_custom()",
            "printf_evil()",
        ):
            self.refuse(setup(after=bad + ";"), params={"pin": 2})
        r = self.ok(setup(after="log_ready();"), params={"pin": 2}, ignore_calls=["log_ready"])
        self.assertIn("log_ready", r["assumptions"][0]["message"])
        self.refuse(setup(after="log_ready();"), params={"pin": 2}, ignore_calls=["other"])

    def test_after_init_and_enable_mutation(self):
        after = """pio_sm_set_enabled(pio,sm,false); pio_sm_claim(pio,sm);
        pio_sm_set_pins(pio,sm,1); pio_sm_set_pins_with_mask(pio,sm,2,3);
        pio_sm_set_pindirs(pio,sm,1); pio_sm_set_pindirs_with_mask(pio,sm,64,65);
        pio_sm_set_out_pins(pio,sm,5,2); pio_sm_set_set_pins(pio,sm,6,1);
        pio_sm_set_in_pins(pio,sm,2); pio_sm_set_jmp_pin(pio,sm,3);
        pio_sm_set_sideset_pins(pio,sm,4); pio_sm_set_wrap(pio,sm,0,1);
        pio_sm_set_clkdiv(pio,sm,8.0f); pio_sm_set_clkdiv_int_frac8(pio,sm,3,128);
        pio_sm_put(pio,sm,12); pio_sm_clear_fifos(pio,sm);
        pio_sm_exec(pio,sm,pio_encode_set(pio_x,9)); pio_sm_restart(pio,sm);"""
        r = self.ok(setup("sm_config_set_in_pin_count(&c,2);", after), source=PIO + "set pins,1\n")
        for k, v in dict(
            initial_pins=2,
            initial_dirs=64,
            out_count=2,
            out_base=5,
            set_base=6,
            side_base=4,
            jmp_pin=3,
            clkdiv=3.5,
            initial_x=9,
        ).items():
            self.assertEqual(r["config"][k], v)
        self.assertEqual(r["initial_tx"], [])
        self.refuse(setup("", after.replace("set_in_pins(pio,sm", "set_in_pins(other,sm")))
        r = self.ok(
            setup(prefix="pio_sm_exec(pio,sm,pio_encode_set(pio_y,8));pio_sm_put(pio,sm,9);"),
            params={"pin": 2},
        )
        self.assertEqual((r["config"]["initial_y"], r["initial_tx"]), (8, []))
        early = (
            "void go(){"
            + ENABLE
            + "}"
            + setup(after="go(); pio_sm_exec(pio,sm,pio_encode_set(pio_x,7));", enable="")
        )
        r = self.ok(early, params={"pin": 2})
        self.assertEqual(r["config"]["initial_x"], 0)
        self.assertEqual(r["host_exec"][0]["translated"], 0xE027)
        self.assertIn("host_exec", [c["code"] for c in r["conditions"]])
        for bad in ("runtime", "pio_encode_mov(pio_pc,pio_x)", "pio_encode_jmp(3)"):
            self.refuse(early.replace("pio_encode_set(pio_x,7)", bad), params={"pin": 2})

    def test_defaults_wrap_and_inheritance(self):
        c = (
            setup()
            .replace("port_program_get_default_config(off)", "pio_get_default_sm_config()")
            .replace("sm, off,", "sm, 0,")
        )
        self.refuse(c, params={"pin": 2})
        self.ok(c, params={"pin": 2}, source=PIO + "jmp 0\n")
        self.ok(
            c.replace(INIT.replace("off", "0"), "sm_config_set_wrap(&c,0,0);pio_sm_init(pio,sm,0,&c);"),
            params={"pin": 2},
        )
        self.refuse(
            c, params={"pin": 2}, source=".program port\n.side_set 1\nin pins,1 side 1\njmp 0 side 0\n"
        )
        inherit = setup(
            prefix="uint off=pio_add_program(pio,&base_program);next=pio_add_program(pio,&port_program);"
        ).replace(DEFAULT, "pio_sm_config c=pio_get_default_sm_config();")
        other = "void jump(){pio_sm_exec(pio,sm,next);}"
        r = self.ok(inherit + other, params={"pin": 2}, source=PIO + "jmp 0\n")
        self.assertEqual(r["host_exec"][0]["word"], 0)
        self.refuse(
            inherit + other.replace("pio,sm", "pio,different"), params={"pin": 2}, source=PIO + "jmp 0\n"
        )

    def test_clock_and_bypass(self):
        div = BIND + "float d=clock_get_hz(clk_sys)/(40*250000); sm_config_set_clkdiv(&c,d);"
        r = self.ok(setup(div), params={"pin": 2}, clk_sys_hz=120000000)
        self.assertEqual(r["rate"]["requested_hz"], 10000000)
        r = self.refuse(setup(div), params={"pin": 2}, clk_sys_hz=125000000)
        self.assertEqual(r["rate"]["requested_hz"], 125000000 / 12)
        self.assertEqual(
            self.ok(setup(div.replace("/(40", "/(40.0f")), params={"pin": 2}, clk_sys_hz=125000000)["config"][
                "clkdiv"
            ],
            12.5,
        )
        self.assertIsNone(self.ok(setup(div), params={"pin": 2})["rate"])
        for call in ("hw_set_bits(&pio->input_sync_bypass, 4);", "pio->input_sync_bypass |= 4;"):
            self.assertEqual(read(setup(BIND + call), params={"pin": 2})["config"]["sync_mask"], 4)

    def test_cross_program_calls_and_injected_jump(self):
        src = (
            setup(name="other")
            .replace("port_program", "peer_program")
            .replace("(uint pin)", "(uint pin, uint sm)")
        )
        src += setup(name="mine").replace("(uint pin)", "(uint pin, uint sm)")
        body = "void driver(){other(7,1);mine(2,0);}"
        self.ok(src + body, source=PIO + ".program peer\nnop\n")
        self.refuse(src + body.replace("7,1", "7,0"), source=PIO + ".program peer\nnop\n")
        self.refuse(setup() + "void patch(){pio->instr_mem[0]=0;}", params={"pin": 2})
        self.refuse(setup(after="c.execctrl=4;"), params={"pin": 2})
        self.refuse(setup(after='if (unsafe()) printf("x");'), params={"pin": 2})
        r = self.ok(setup(enable=ENABLE + "pio_sm_exec(pio,sm,pio_encode_jmp(off));"), params={"pin": 2})
        self.assertEqual(r["host_exec"][0]["translated"], 0)
        self.assertEqual(r["host_exec"][0]["file"], "driver.cpp")
        self.refuse(setup(enable=ENABLE + "pio_sm_exec(pio,sm,word);"), params={"pin": 2})

    def test_pointer_initializer_and_shadowing(self):
        src = "void prepare(pio_sm_config *d,uint base){ *d=port_program_get_default_config(base);sm_config_set_in_pins(d,2);}"
        src += "void start(){pio_sm_config c;prepare(&c,off);" + INIT + ENABLE + "}"
        self.ok(src)
        self.refuse(src.replace("*d=port_program_get_default_config(base);", ""))
        self.ok(setup("uint b=2; { uint b=8; } sm_config_set_in_pins(&c,b);"))
        self.refuse(setup("{ uint b=8; } sm_config_set_in_pins(&c,b);"))
        self.refuse(setup("sm_config_set_in_pins(&c,1<<pin);"), assign=True)
        self.refuse(setup(after="pio_sm_put(pio,sm,pin);"), assign=True)
        self.refuse(setup("if(pin) sm_config_set_in_pins(&c,2);"), assign=True)
        self.assertIn("pin", read(setup("if(pin) sm_config_set_in_pins(&c,2);"))["missing_params"])

    def test_init_and_restart_effects(self):
        body = ".program port\n.side_set 2\nnop side 0\n"
        src = setup(
            "sm_config_set_sideset_pins(&c,2);",
            prefix="pio_sm_set_pins(pio,sm,8);pio_sm_set_consecutive_pindirs(pio,sm,2,2,true);",
        )
        r = read(src, source=body)
        self.assertEqual(r["config"]["initial_pins"], 0)
        self.assertEqual(read(src, source=body.replace("2\n", "2 opt\n"))["config"]["initial_pins"], 8)
        startup = """pio_sm_put(pio,sm,42);pio_sm_exec(pio,sm,pio_encode_pull(false,true));
        pio_sm_exec(pio,sm,pio_encode_mov(pio_isr,pio_osr));pio_sm_restart(pio,sm);"""
        self.refuse(setup(after=startup), params={"pin": 2})
        r = self.ok(
            setup(after=startup + "pio_sm_put(pio,sm,9);pio_sm_exec(pio,sm,pio_encode_pull(false,true));"),
            params={"pin": 2},
        )
        self.assertEqual(r["config"]["initial_osr"], 9)
        self.assertEqual(r["config"]["initial_isr"], 0)

    def test_compiler_linkage_and_argument_roles(self):
        wrapper = '#ifdef __cplusplus\nextern "C" {\n#endif\n' + setup() + "\n#ifdef __cplusplus\n}\n#endif"
        self.ok({"driver.h": wrapper}, params={"pin": 2})
        self.refuse({"driver.h": setup("sm_config_set_in_pins(&c,PORT);") + "\n#define PORT 2\n"})
        self.refuse(
            setup(after="bad();")
            .replace("port_program_get_default_config(off)", "pio_get_default_sm_config()")
            .replace("sm, off,", "sm, 0,"),
            source=PIO + "jmp 0\n",
            params={"pin": 2},
        )
        src = setup("sm_config_set_in_pins(&c,a);sm_config_set_jmp_pin(&c,b);")
        r = self.ok(src, 0, source=".program port\nin pins,3\njmp pin 0\n", assign=True)
        self.assertEqual(r["config"]["jmp_pin"], 3)
        r = self.refuse(setup(enable=ENABLE + "pio_sm_exec(pio,sm,word);"), params={"pin": 2})
        self.assertIn("word", r["missing_params"])

    def test_cli_files_and_directory(self):
        output = Path("test/output")
        output.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output) as work:
            path = Path(work) / "sample.pio"
            path.write_text(PIO)
            driver = path.with_suffix(".c")
            driver.write_text(setup())
            extra = path.with_suffix(".hpp")
            extra.write_text("void other(){}")
            self.assertEqual(convert_file(path, host=[work], assign_pins=True)[0].verdict, "unchanged")
            raw = subprocess.check_output(
                [
                    sys.executable,
                    "tools/pio_convert.py",
                    path,
                    "--host",
                    driver,
                    "--host",
                    extra,
                    "--assign-pins",
                ]
            )
            self.assertEqual(json.loads(raw)[0]["config"]["in_base"], 0)
