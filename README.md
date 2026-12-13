# Godot MCP

Lokální server pro Godot 4.8 a GDScript. Agenti přes MCP stdio upravují projekt, ovládají otevřený editor a testují běžící hru. Server má 40 nástrojů, tři čitelné zdroje a tři pracovní prompty. Vystačí s Pythonem 3.10+ ze standardní instalace a editorem Godotu. Ověřená platforma je macOS na Apple Silicon. Pro koordinaci procesů používá POSIX `flock`.

**[Příručka pro agenty](GUIDE.md)** obsahuje argumenty nástrojů, příklady tvorby postavy a animační stopy, ovládání debuggeru a práci s logy. Klient ji může číst přímo přes `godot://guide`.

## Připojení

V [clients](clients) jsou připravené záznamy pro tento počítač a přiložený [testovací projekt](demo/project.godot). Vlož do nastavení klienta pouze příslušnou položku serveru `godot`. Zachovej ostatní servery.

| Klient | Připravený záznam | Vlastní projekt |
|---|---|---|
| Codex | [TOML](clients/codex.toml) | `python3 client_config.py codex "/cesta/ke/hre"` |
| Claude Code | [JSON](clients/claude.json) | `python3 client_config.py claude "/cesta/ke/hre"` |
| Cursor | [JSON](clients/cursor.json) | `python3 client_config.py cursor "/cesta/ke/hre"` |

Generátor jen vypíše záznam. Nic neinstaluje ani nemění v klientovi. Zadej existující adresář s `project.godot`, případně prázdnou složku pro `project_init`. Pro více agentů nad jednou hrou používej stejný kořen projektu a odlišné `--agent`. Každé spojení navíc získá vlastní ID relace.

Ruční spuštění serveru pro klienta používajícího stdio

```sh
python3 src/server.py --project "/cesta/ke/hre" --agent level-designer
```

Server hledá `godot4`, `godot` a aplikaci v `/Applications/Godot.app`. Přepínačem `--godot` lze zadat absolutní cestu ke konkrétnímu spustitelnému souboru. Všechny cesty v připravených záznamech jsou absolutní. Po přestěhování projektu nebo změně Pythonu vygeneruj odpovídající záznam znovu.

## První ověření agenta

V klientovi připojeném k ukázkovému projektu můžeš použít tento pokyn.

> Zkontroluj project_info. Spusť game_start s headless=false, přečti live_tree a pořiď capture. Přes game_input stiskni a uvolni ui_accept. Přečti vlastnost text uzlu Title a znovu pořiď snímek. Ověř Count 1, načti game_profile a dohledání vstupu v logs podle trace. Pak hru zastav. Použij nativní nástroje.

Práce se soubory, scénami na disku, importem a samostatnou hrou funguje bez editorového pluginu. Pro živý editor použij při zavřeném editoru `editor_install` s revizí z `project_info`. Vytvoří spravovaný adresář `addons/godot_mcp` a aktivuje ho přes ProjectSettings. Respektuje ostatní pluginy. Aktualizaci odmítne při místně upravených souborech pluginu. Godot při uložení nastavení může přeuspořádat soubor a odstranit komentáře. Stejná operace s `enabled=false` plugin vypne a ponechá soubory. Před instalací je vhodné mít projekt pod správou verzí.

**Aktualizace z verze 1** vyžaduje znovu spustit MCP a ukončit starou hru. Pro projekt s nainstalovaným pluginem zavři editor, zavolej `editor_install` s aktuálním `expected` a znovu spusť editor. Verze 2 používá protokol 2. Cestu k serveru v klientovi můžeš ponechat.

`editor_start` otevře editor nebo jej spustí v režimu headless. Pro ladění a jazykové služby nastav dvě různá čísla volných lokálních portů, například `lsp_port=6205` a `dap_port=6206`. Klienti LSP a DAP se připojují jen na loopback k portům konkrétní relace spuštěné přes MCP. Pro práci s již otevřeným editorem musí být most nainstalovaný a aktivní.

## Rozdělení práce

| Oblast | Nástroje |
|---|---|
| Projekt a koordinace | `project_info`, `project_init`, `project_lease`, `project_settings`, `project_import`, `project_export` |
| Soubory a skripty | `files`, `file_read`, `file_write`, `file_patch`, `file_move`, `file_delete`, `script_check`, `test_run` |
| Nativní objekty a zdroje | `api`, `api_audit`, `native_handles`, `asset_info`, `scene_tree`, `scene_edit`, `resource`, `native_batch` |
| Editor a ladění | `editor_install`, `editor_start`, `editor`, `language`, `debug` |
| Sdílený živý stav | `live_status`, `live_tree`, `live_edit`, `live_set`, `live_stop`, `capture` |
| Běžící hra | `game_start`, `game_control`, `game_input`, `game_call`, `game_profile` |
| Pozorování a výjimky | `logs`, `script_task` |

Směrování operací a kontrolu vstupů zajišťuje [server](src/server.py) podle [katalogu](src/catalog.py). [Spouštění Godotu](src/engine.py) používá přímo binárku bez shellu. [Offline vrstva](bridge/offline.gd) načítá a ukládá přes ResourceLoader, PackedScene, ResourceSaver a ProjectSettings. [Operace se stromem](bridge/graph.gd) používají tytéž funkce v různých režimech. [Živý most](bridge/live.gd) pracuje na hlavním vlákně Godotu. Pro předávání lokálních požadavků slouží atomická výměna souborů v `.godot/gdmcp`, kontrolovaná nejvýše jednou za 25 ms a nejvýše jednou za snímek. MCP neotevírá veřejný síťový server.

## Rozsah nativního API

**Přednost má nativní API.** Pro běžnou práci použij specializovaný nástroj. Další veřejné operace zpřístupňuje `native_batch`. [Most](bridge/native.gd) používá ClassDB, singletony běžícího procesu, statické metody, hodnoty Variant, signály a odkazy na skutečné objekty. [Reference](bridge/handles.gd) lze v editoru a ve hře podržet přes několik požadavků stejného klienta.

[Inventář](src/api.py) čte export `--dump-extension-api` přímo ze zvolené binárky. [Reflexe](bridge/reflection.gd) zjišťuje skutečné rozhraní v jednotlivých procesech. `api` vrací signatury, konstanty a typy. `api_audit` porovnává dvojice třída a metoda bez započítání zděděných kopií. Agent může zjistit, co je dostupné v konkrétním projektu, včetně tříd přidaných za běhu.

Výsledky z přiloženého projektu v Godotu 4.8 stable na macOS

| Měřená položka | Editor | Hra | Offline |
|---|---:|---:|---:|
| Třídy v ClassDB | 1 540 | 1 086 | 1 086 |
| Registrované služby | 42 | 40 | 40 |
| Deklarace z exportu nalezené v ClassDB | 17 205 / 17 205 | 17 205 / 17 205 | 17 205 / 17 205 |
| Další deklarace v tomto procesu | 397 | 192 | 192 |
| Metody instancí / statické metody | 15 997 / 117 | 15 265 / 110 | 15 265 / 110 |
| Virtuální metody volané enginem | 1 461 | 1 461 | 1 461 |
| Vyžadují přechod do editoru | 0 | 535 | 535 |
| Spravovaný životní cyklus | 2 | 1 | 1 |
| Omezené metody | 25 | 25 | 25 |

Přítomnost deklarace neprokazuje úspěch každého volání. Záleží na platné instanci, argumentech, platformě, ovladači, aktuálním vlákně a stavu enginu. Některé služby jsou na dané platformě jen registrované. Audit ověřil také dostupnost všech 1 000 vazeb metod vestavěných typů přes Callable a syntaxi volání 112 globálních funkcí. Dvě další globální funkce pro binární serializaci a deserializaci s vloženými objekty jsou omezené. Mezi omezenými metodami jsou například přístup k prostředí, spouštění procesů a přímé dosazení zdrojového kódu.

**GDScript pro chybějící funkce** spouští `script_task` nad existujícím souborem s kontrolou otisku a povinným odůvodněním. U projektových metod mimo ClassDB vyžaduje odůvodnění také `game_call`. Oprávněnost výjimky posuzuje agent, důvod je v žurnálu. Nikdy tak neobcházej bezpečnostní omezení. Herní skripty, signály, virtuální metody a testy se spouštějí v obvyklém životním cyklu Godotu. Most nepřijímá úryvky GDScriptu k dynamické kompilaci.

## Provoz a hranice

- Používej důvěryhodné lokální projekty bez přístupových údajů. Server ani Godot neposkytují izolaci nedůvěryhodného kódu. Filtr cest omezuje souborové nástroje na projekt, odmítá skryté a citlivě pojmenované soubory, symbolické odkazy a vícenásobně odkazované soubory. Nativní metody, importéry a kód projektu mají oprávnění procesu Godotu.
- Jeden projekt sdílí jeden aktivní editor a jednu samostatnou hru. Editorové Play s debuggerem je oddělené od hry spuštěné přes `game_start`. Při ukončení klienta se server pokusí zastavit procesy, které spustil. Editor s neuloženými scénami automaticky nezavře. Před ukončením koordinuj sdílenou relaci s ostatními agenty.
- Úpravy souborů a uložených scén používají revize a atomickou výměnu cílového souboru. Operace nad více soubory, libovolné nativní metody a živé dávky obecnou transakci nemají. Editorové `live_edit` a `live_set` používají UndoRedo. Při externích úpravách počítej s obnovou otevřené scény. Změny v projektových skriptech uložených jen v paměti editoru server nevidí.
- Limit požadavku je 8 MiB, editovatelného textového souboru 4 MiB, čteného úseku 1 MiB a textového výsledku 2 MiB. Obrázky se vracejí zvlášť. Používej stránkování a vybírej pouze potřebné vlastnosti. Dávka scény přijímá nejvýše 1 000 operací a nativní dávka 512. `scene_edit` pracuje s `.tscn`, `resource` s `.tres`. Velké binární podklady zpracovává import Godotu.
- [Žurnál](src/journal.py) používá čtyři rotující soubory JSONL po 4 MiB. Záznam obsahuje čas UTC, pořadí, agenta, relaci, trace, zdroj, závažnost a u volání dobu běhu. Pro `native_batch` vyhledej `source=native` a `trace`. Uvidíš pořadí a čas každé provedené operace v mikrosekundách bez hodnot argumentů. Server neukládá celé vstupní dokumenty. Zprávy filtruje na běžné citlivé vzory, úplné odstranění citlivých údajů z výpisů hry nelze garantovat. Běžné systémové logy Godotu mají samostatný životní cyklus.
- Nativní logger zachycuje umístění chyb a dostupné snímky zásobníku. Drží nejvýše 256 událostí mezi požadavky a hlásí počet zahozených. Procesy řízené MCP navíc průběžně posílají konzolový výstup. Zdroje MCP zahrnují `godot://project`, `godot://issues` a `godot://guide`. Prompty `diagnose`, `playtest` a `edit_scene` přijímají zadání v argumentu `goal`.

## Ověření

Testy vytvářejí krátkodobé projekty a používají nezávislého klienta stdio. První příkaz ověřuje mimo jiné dva souběžné klienty, nativní dávky, zachování UID, obnovu scény po Undo, LSP, breakpoint, zásobník, proměnné, export PCK a rotaci žurnálu. [Testy nativního rozhraní](tests/test_native.py) porovnávají samostatný export enginu s inventářem, získávají všech 42 služeb editoru a spouštějí všech 156 konstruktorů, 751 přetížení operátorů a 210 konstant vestavěných typů. Kontrolují i oddělení klientů, zánik referencí, události a skutečné volání projektového callbacku. Druhý příkaz vyžaduje grafickou relaci a krátce otevře editor a testovací hru.

```sh
python3 -m unittest discover -s tests -v
python3 tests/window_test.py
```

Ověření proběhlo s Godotem 4.8 a Pythonem 3.10 na macOS. Ověřený export je datový balíček PCK. Samostatné spustitelné buildy debug a release, jiné platformy, všechny kombinace nativních metod a načtení do skutečných uživatelských profilů jednotlivých klientů nebyly součástí tohoto ověření.

Technické podklady jsou [MCP lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle), [MCP tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools), [ClassDB](https://docs.godotengine.org/en/stable/classes/class_classdb.html), [Engine](https://docs.godotengine.org/en/stable/classes/class_engine.html), [@GlobalScope](https://docs.godotengine.org/en/stable/classes/class_%40globalscope.html), [Callable](https://docs.godotengine.org/en/stable/classes/class_callable.html), [Expression](https://docs.godotengine.org/en/stable/classes/class_expression.html), [EditorInterface](https://docs.godotengine.org/en/stable/classes/class_editorinterface.html), [Godot Logger](https://docs.godotengine.org/en/stable/classes/class_logger.html), [nativní JSON](https://docs.godotengine.org/en/stable/classes/class_json.html) a [LSP a DAP v Godotu](https://docs.godotengine.org/en/stable/tutorials/editor/external_editor.html#lsp-dap-support).
