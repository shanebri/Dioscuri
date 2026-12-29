"""Adversarial C and C++ snippets. All of the host text here is synthetic."""

import unittest

from tools.pio_convert import convert

PIO = ".program port\nout pins,1\nin pins,1\n"
DEFAULT = "pio_sm_config cfg = port_program_get_default_config(0);"
PINS = "sm_config_set_out_pins(&cfg,4,1);sm_config_set_in_pins(&cfg,5);"
SHIFT = "sm_config_set_out_shift(&cfg,false,true,8);"
INIT = "pio_sm_set_consecutive_pindirs(io,id,4,1,true);pio_sm_init(io,id,0,&cfg);"
ENABLE = "pio_sm_set_enabled(io,id,true);"
EXEC = "pio_sm_exec(io,id,0xe023)"
CHANGE = "pio_sm_set_out_pins(bus,n,9,1);"
PUT = "pio_sm_put_blocking(io,id,delay);"
PULL = "pio_sm_exec(io,id,pio_encode_pull(false,true));"
MOVE = "pio_sm_exec(io,id,pio_encode_mov(pio_x,pio_osr));"


def setup(before="", during="", stopped="", running="", other="", *, pins=PINS):
    return (
        "void start(PIO io, uint id){\n"
        + before
        + DEFAULT
        + "\n"
        + pins
        + "\n"
        + during
        + INIT
        + stopped
        + ENABLE
        + running
        + "\n}\n"
        + other
    )


def read(src, **opts):
    host = src if isinstance(src, dict) else {"driver.cpp": src}
    return convert(PIO, {"port": opts}, host=host)[0].report


class Review(unittest.TestCase):
    def ok(self, src, **opts):
        r = read(src, **opts)
        self.assertEqual(r["verdict"], "unchanged", r["reasons"])
        return r

    def refuse(self, src, **opts):
        r = read(src, **opts)
        self.assertEqual(r["verdict"], "needs_edits", r)
        self.assertFalse(r["firmware"])
        return r

    def test_splicing_and_physical_lines(self):
        for newline in ("\n", "\r\n"):
            splice = chr(92) + newline
            bad = setup(during="// tail " + splice + SHIFT + newline)
            r = self.refuse(bad)
            self.assertFalse(r["config"]["autopull"])
            self.assertIn("spliced", str(r["reasons"]))
            src = (
                "#define FIRST (2 + "
                + splice
                + "2)\n"
                + setup(
                    before='const char *s = "opaque '
                    + splice
                    + SHIFT
                    + '";\n'
                    + "// tail "
                    + splice
                    + "yes\n",
                    pins=PINS.replace("4", "FIRST").replace("out_pins", "out_" + splice + "pins"),
                )
            )
            r = self.ok(src)
            self.assertEqual(r["config"]["out_base"], 4)
            self.assertEqual(r["field_sources"]["out_base"]["line"], 9)
            self.assertEqual(r["field_sources"]["in_base"]["line"], 10)
            self.assertEqual(r["field_sources"]["entry"]["line"], 11)
        self.refuse(setup(during="sm_config_set_\\\nout_shift(&cfg,missing,true,8);"))

    def test_raw_strings_characters_and_digit_separators(self):
        fake = """char quote='"'; char brace='{'; char end='}';
        const char *s=u8R"tag(" } /* \
        pio_sm_set_wrap(io,id,2,3); // "))
        )tag";"""
        src = setup(before=fake, during="sm_config_set_clkdiv(&cfg,1'024);")
        r = self.ok(src)
        self.assertEqual(r["config"]["clkdiv"], 1024)
        self.assertFalse(r["host_exec"])
        self.refuse(src.replace(')tag"', ')bad"'))
        injected = src.replace(')tag";', ')tag";' + EXEC + ";")
        self.assertEqual(self.ok(injected)["config"]["initial_x"], 3)
        self.refuse(injected.replace("0xe023", "word"))

    def test_nested_preprocessor_and_elif(self):
        src = setup(
            during="""
#if 0
#if 1
  pio_sm_exec(io,id,word);
#endif
#elif 0
  pio_sm_set_config(io,id,NULL);
#elif 1
  sm_config_set_out_shift(&cfg,false,false,16);
#else
  sm_config_set_out_shift(&cfg,true,true,8);
#endif
"""
        )
        r = self.ok(src)
        self.assertEqual(r["config"]["pull_threshold"], 16)
        self.refuse(src.replace("#elif 0", "#elif PICO_FEATURE"))
        self.refuse(src.replace("#if 0", "#if 1"))
        self.ok("#if 0\n#define M() " + EXEC + "\n#endif\n" + setup(running="M();"))

    def test_unstructured_control(self):
        for code in ("if(skip) goto here;" + SHIFT + "here:;", "again:;", "goto end; end:;"):
            with self.subTest(code=code):
                self.refuse(setup(during=code))
        self.refuse(setup(before="helper();", other="void helper(){ if(x)goto leave; leave:;}"))
        self.ok(setup(before="uint k=true?2:5;", other="void other(){jump: goto jump;}"))
        self.refuse(setup(during="switch(k){case 1:" + SHIFT + "case 2:break;default:break;}"))
        self.refuse(setup(stopped="return false;"))
        self.refuse(setup(during="if (bad) return;"))
        self.refuse(setup(before="return;"))
        self.ok(setup(before="if (bad) return -1;"))

    def test_once_and_sequencing(self):
        r = self.ok(setup(during="do { " + SHIFT + " } while(0);"))
        self.assertTrue(r["config"]["autopull"])
        self.refuse(setup(during="do{" + SHIFT + "}while(again);"))
        r = self.ok(setup(pins=PINS.replace(";", ",", 1)))
        self.assertEqual(r["config"]["out_base"], 4)
        self.refuse(setup(during="(" + SHIFT[:-1] + ", 0);"))
        self.refuse(setup(running="ready && " + EXEC + ";"))
        self.refuse(setup(before="int k=4; if(k++){}", pins=PINS.replace("4", "k")))

    def test_setup_guard_and_suffix(self):
        for guard in ("!active", "!pio_sm_get_enabled(io,id)", "!taken[bank]"):
            src = (
                setup(stopped=PUT + PULL + MOVE)
                .replace(DEFAULT, "if (" + guard + ") {" + DEFAULT)
                .replace(INIT, INIT + "} else {printf(0);}")
            )
            r = self.ok(src, params={"delay": 27})
            self.assertEqual(r["config"]["initial_x"], 27)
            self.assertIn(guard, str(r["assumptions"]))
            self.refuse(src.replace("printf(0);", "pio_sm_set_config(io,id,other);"))
        for args in ("PIO io,uint id", ""):
            call = "start(io,id);" if args else "start();"
            src = setup().replace("PIO io, uint id", args).replace(ENABLE, "")
            src += "void use(){if(!active)" + call + ENABLE + "}"
            r = self.ok(src)
            self.assertIn("!active", str(r["assumptions"]))
            self.refuse(src.replace("!active", "false"))
        self.refuse(setup(during="if(unknown) " + SHIFT))
        self.refuse(setup().replace(INIT, "if (flag){" + INIT + "}"))
        self.refuse(
            setup().replace(DEFAULT, "\n#if PICO_BUILD\n" + DEFAULT).replace(ENABLE, ENABLE + "\n#endif\n")
        )

    def test_runtime_reconfiguration(self):
        for call in (
            CHANGE,
            "pio_sm_set_wrap(bus,n,0,1);",
            "pio_sm_set_clkdiv(bus,n,3);",
            "pio_sm_set_clkdiv_int_frac(bus,n,1,0);",
            "pio_sm_set_config(bus,n,&copy);",
            "pio_sm_set_pins(bus,n,0);",
            "pio_sm_set_pindirs_with_mask(bus,n,1,2);",
            "pio_sm_set_consecutive_pindirs(bus,n,1,1,false);",
            "pio_sm_hw_t *ptr=&bus->sm[n];ptr->execctrl=0;",
            "pio_sm_hw_t *ptr=&bus->sm[n];hw_set_bits(&ptr->pinctrl,1);",
            "return (bus->sm[n].shiftctrl >>= 1);",
            "bus->instr_mem[2]=3;",
        ):
            with self.subTest(call=call):
                self.refuse(setup(other="void rebind(PIO bus,uint n){" + call + "}"))
        safe = "pio_sm_set_enabled(bus,n,false);pio_sm_restart(bus,n);pio_sm_clear_fifos(bus,n);pio_sm_put(bus,n,2);pio_sm_get(bus,n);pio_sm_drain_tx_fifo(bus,n);"
        self.ok(setup(other="void service(PIO bus,uint n){" + safe + "}"))
        src = setup(other="void z(){pio_sm_set_wrap(pio0,1,0,1);}").replace("(io,id,", "(pio0,0,")
        self.ok(src)
        self.ok(src.replace("(pio0,1", "(pio1,0"))
        self.refuse(src.replace("(pio0,1", "(pio0,0"))
        self.refuse(
            setup(
                stopped="set_period(io,id);",
                other="void set_period(PIO p,uint s){pio_sm_set_clkdiv(p,s,1);} void change(){set_period(x,y);}",
            )
        )

    def test_hidden_injections(self):
        for expr in (
            "subscribe(1,[](Timer *t)->bool{" + EXEC + ";return true;},0);",
            "auto result=(" + EXEC + ",0);",
            "if((" + EXEC + ",ok)){}",
            "return (" + EXEC + ",true);",
            "consume(call(" + EXEC + "));",
            "(pio_sm_exec)(io,id,0xe023);",
            "auto inject=pio_sm_exec; inject(io,id,word);",
        ):
            with self.subTest(expr=expr):
                self.refuse(setup(running=expr))
        for macro in (
            "#define INJECT() " + EXEC,
            "#define DOIT " + EXEC + "\n#define INJECT() DOIT",
            "#define INJECT() do { " + EXEC + "; } while (0)",
        ):
            self.refuse(macro + "\n" + setup(running="INJECT();"))
            self.ok(macro + "\n" + setup())
        self.refuse(setup(other="auto callback=[](){" + EXEC + ";};"))
        self.refuse(setup(other="void inject(){" + EXEC + ";}", running="sink(inject());"))
        r = self.ok(setup(other="void timer(PIO p,uint s){pio_sm_exec(p,s,0xe023);}"))
        self.assertEqual(r["host_exec"][0]["word"], 0xE023)
        self.assertIn("host_exec", [a["code"] for a in r["conditions"]])
        self.refuse(setup(other="void timer(PIO p,uint s){pio_sm_exec(p,s,word);}"))
        self.ok(setup(running="if(false){" + EXEC + ";}"))

    def test_calls_before_config_and_runtime_values(self):
        for prefix in (
            "adjust(io,id);",
            "if (!adjust(&io,&id)) return -1;",
            "PIO bus=io; adjust(bus);",
            "int k=adjust(id);",
        ):
            r = self.ok(setup(before=prefix))
            self.assertIn("adjust", str(r["assumptions"]))
        self.assertNotIn("adjust", str(self.ok(setup(before="adjust(other);"))["assumptions"]))
        self.refuse(setup(during="adjust(io,id);"))
        src = setup(before="uint delay=read_ticks()/3;", stopped=PUT + PULL + MOVE)
        self.assertIn("delay", self.refuse(src)["missing_params"])
        self.assertEqual(self.ok(src, params={"delay": 11})["config"]["initial_x"], 11)
        src = src.replace("uint delay=read_ticks()/3;", "").replace(",delay);", ",read_ticks() / 3);")
        self.assertIn("read_ticks() / 3", self.refuse(src)["missing_params"])
        self.assertEqual(self.ok(src, params={"read_ticks() / 3": 17})["config"]["initial_x"], 17)

    def test_cpp_ambiguous_bindings(self):
        self.refuse(setup(before="static int k=4;", pins=PINS.replace("4", "k"), running="k++;"))
        self.ok(setup(before="static const int k=4;", pins=PINS.replace("4", "k")))
        defaulted = "void tune(PIO io,uint id,int amount=2){pio_sm_set_clkdiv(io,id,amount);}"
        self.refuse(setup(stopped="tune(io,id);", other=defaulted))
        self.ok(setup(stopped="tune(io,id,2);", other=defaulted))
        self.refuse(
            setup(
                stopped="tune(io,id,2);", other=defaulted + defaulted.replace("int amount=2", "float amount")
            )
        )
        self.refuse(
            setup(
                running="apply<1>(io,id);", other="template<int V> void apply(PIO io,uint id){" + EXEC + ";}"
            )
        )
        self.refuse("template<class T> " + setup())

    def test_explicit_profile_covers_data_only(self):
        opts = dict(initial_osr=7, initial_x=7)
        src = setup(stopped=PUT + PULL + MOVE)
        self.refuse(src, initial_x=7)
        self.refuse(src, initial_osr=7)
        r = self.ok(src, **opts)
        self.assertFalse(r["missing_params"])
        self.assertEqual(r["initial_tx"], [])
        self.refuse(setup(stopped=PUT), **opts)
        self.refuse(
            setup(stopped=PUT + PULL + "pio_sm_exec(io,id,pio_encode_out(pio_isr,32));"), initial_isr=7
        )
        self.refuse(setup(stopped="pio_sm_exec(io,id,unknown);"), **opts)
        self.ok(setup(stopped="pio_sm_exec(io,id,pio_encode_set(pio_x,amount));"), initial_x=3)
        self.refuse(setup(stopped="pio_sm_exec(io,id,pio_encode_set(pio_x,32));"), initial_x=3)
        self.ok(setup(pins=PINS.replace("5", "board.in")), in_base=5)
        self.ok(setup() + "void a(){start(io,0);} void b(){start(io,1);}", sm=0)
        r = self.refuse(setup(other="void rebind(PIO bus,uint n){" + CHANGE + "}"), out_base=4)
        self.assertIn("omit the host file", str(r["reasons"]))

    def test_other_ways_effects_escape(self):
        for other in (
            "auto send=&pio_sm_exec; void cb(){send(io,id,word);}",
            "void patch(PIO p,uint n){uint *reg=&p->sm[n].execctrl; *reg=0;}",
            "void middle(){start(io,id);} void top(){middle();pio_sm_exec(io,id,word);}",
            "void cb(){pio_sm_config spare=peer_program_get_default_config(0);" + CHANGE + "}",
            "void cb(){pio_sm_config spare=peer_program_get_default_config(0);pio_sm_init(bus,other,0,&spare);"
            + CHANGE
            + "}",
        ):
            with self.subTest(other=other):
                self.refuse(setup(other=other))
        self.refuse(setup(during="do { if(stop) break;" + SHIFT + "}while(0);"))
        self.refuse(
            "#if PICO_FEATURE\n#define PATCH() "
            + EXEC
            + "\n#else\n#define PATCH() ignore()\n#endif\n"
            + setup(running="PATCH();")
        )
        self.refuse(
            setup().replace(DEFAULT, "if(first){" + DEFAULT).replace(INIT, INIT + "}else{adjust(io,id);}")
        )
        self.assertIn("tweak", str(self.ok(setup(before="tweak((io));"))["assumptions"]))

    def test_host_plus_profile(self):
        profile = dict(out_base=4, out_count=1, in_base=5, initial_dirs=16)
        self.ok("void diagnostics(){printf(1);}", **profile)
        self.refuse("void patch(){pio_sm_set_wrap(io,id,0,7);}", **profile)
        self.refuse("void patch(){pio_sm_exec(io,id,word);}", **profile)
        src = (
            setup(stopped=PUT + PULL + MOVE)
            .replace(DEFAULT, "if(!active){" + DEFAULT)
            .replace(INIT, INIT + "}")
        )
        got = self.ok(src, **profile, initial_x=17, initial_osr=17)
        plain = convert(PIO, {"port": dict(profile, initial_x=17, initial_osr=17)})[0]
        self.assertEqual(got["registers"], plain.report["registers"])

    def test_guards_cannot_mask_a_second_configuration(self):
        src = setup().replace(DEFAULT, "if(free){" + DEFAULT).replace(ENABLE, ENABLE + "}")
        self.refuse(src.replace(ENABLE + "}", ENABLE + "}" + INIT))
        self.refuse(
            src.replace(ENABLE + "}", ENABLE + "} else {" + DEFAULT + PINS + SHIFT + INIT + ENABLE + "}")
        )
        self.refuse(src.replace(ENABLE + "}", ENABLE + "} pio_sm_set_clkdiv(io,id,32);"))
        self.ok(src.replace(ENABLE + "}", ENABLE + "} pio_sm_put(io,id,42);"))

    def test_multiple_samples_and_runtime_callbacks(self):
        reads = "uint hi=gpio_get(left); uint lo=gpio_get(right);"
        encoded = "pio_sm_exec(io,id,pio_encode_set(pio_x,hi<<1|lo));"
        src = setup(stopped=reads + encoded)
        values = {"gpio_get(left)": 1, "gpio_get(right)": 0}
        self.assertTrue(set(values) <= set(self.refuse(src)["missing_params"]))
        self.assertEqual(self.ok(src, params=values)["config"]["initial_x"], 2)
        service = "void timer(PIO bus,uint n){pio_sm_set_enabled(bus,n,false);}"
        self.ok(setup(running="subscribe(timer);", other=service))
        self.refuse(
            setup(
                stopped="tune(io,id);",
                running="subscribe(tune);",
                other="void tune(PIO bus,uint n){" + CHANGE + "}",
            )
        )
        self.refuse("#define sm_config_set_in_pins(c,p) ((void)0)\n" + setup())
        self.refuse(
            setup()
            .replace(DEFAULT, "if(first){" + DEFAULT)
            .replace(INIT, INIT + "}else{io->sm[id].pinctrl=1;}")
        )
