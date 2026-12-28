# MOVA ViAX 300 deep dive (plus Ecovacs GOAT O600 RTK connectivity check)

Research date: 28 December 2026. Primary source for behaviour/specs is the official MOVA ViAX 250/300 User Manual (EN section, model MVVV1200), downloaded as a PDF from Hornbach's media server: https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf (cited below as "Manual"). Access notes: MOVA's Zendesk support articles (movatech.zendesk.com) returned HTTP 403, Harvey Norman AU pages returned a bot-check page, forum.mova-tech.com did not resolve in this session's network, Alza.cz reviews returned 403, and the MOVA AU product page (au.mova.tech/products/viax-300) returned 404. Findings from those sources rely on search-result snippets and are flagged as such.

## Identity, Australian price and availability

### Takeaway
The ViAX 300 (model MVVV1200, camera-only "UltraEyes 1.0" navigation, 300 m² rating) is listed in Australia at RRP AUD $1,499 and was on sale for AUD $999 at both JB Hi-Fi and The Good Guys over Boxing Day 2026 (Good Guys deal shown ending 06/01/27), with a 3-year manufacturer warranty.

### Cited Findings
- JB Hi-Fi lists "MOVA Viax 300 Robotic Lawn Mower" (model 010901AA000352, SKU 910116) at RRP $1,499, sale price $999, 3-year manufacturer's warranty; at fetch time the page showed "Not available" (likely sold out online) and a 5/5 star rating with no visible review count — [JB Hi-Fi](https://www.jbhifi.com.au/products/mova-viax-300-robotic-lawn-mower)
- The Good Guys lists the same model at $999 (delivery from $11), tagged as a Boxing Day deal ending 06/01/27, "online only", ordered from supplier at purchase, 3-year manufacturer's warranty, "No reviews found for this product" — [The Good Guys](https://www.thegoodguys.com.au/mova-viax-300-robotic-lawn-mower-010901aa000352)
- Harvey Norman AU also stocks it; BHG AU (Sept 2026) quoted $1,499 at Mova, JB Hi-Fi and Harvey Norman — [BHG AU](https://www.bhg.com.au/shopping/mova-viax-300-review/); Daily Addict (Nov 2026) reported a Black Friday price of $1,299 (usually $1,499) at Harvey Norman and au.mova.tech — [Daily Addict](https://www.dailyaddict.com.au/mova-viax-300-robot-lawn-mower-review/)
- Manual spec table: ViAX 300 = model MVVV1200; 595 x 380 x 272 mm; 9.4 kg; recommended working capacity 300 m²; mowing efficiency "Standard: 300 m²/day, Efficient: 500 m²/day"; cutting height 20–60 mm (manual knob); cutting width 20 cm; charging time 45 min; mowing time per charge 50 min; sound power 57 dB(A); operating temp 0–50 °C (recommended 10–35 °C); robot IPX6, charging station IPX4, power supply IP67; max slope 40% (22°); battery 18 V 2.5 Ah (MBPM10), also compatible with 5 Ah MBPM20 — [Manual](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Good Guys spec list adds: UltraEyes 1.0 AI dual-vision (110° horizontal / 75° vertical FOV), Wi-Fi 2.4 GHz + Bluetooth, 45 Wh battery, run time up to 50 min, charge up to 45 min, safety features "real-time tracking, off-map alarm, lift-up alerts, AirTag storage, PIN code"; box: robot, charging station, power supply, 8 stakes, hex key, cloth, manual, QSG, 9 spare blades + 9 screws — [The Good Guys](https://www.thegoodguys.com.au/mova-viax-300-robotic-lawn-mower-010901aa000352)
- JB Hi-Fi spec list: 50 m detection range, 120° x 70° FOV (differs from Good Guys' 110° x 75°), obstacle height up to 4 cm, minimum passage width 60 cm, multi-zone with separate mowing times/settings per zone, 2 independent maps, "non-mowing pathways between zones are supported", lift alert in app — [JB Hi-Fi](https://www.jbhifi.com.au/products/mova-viax-300-robotic-lawn-mower)
- UK launch pricing/positioning: ViAX 300 £519, UltraEyes 1.0, up to 40% slope, 60 cm narrow pathways, climbs up to 4 cm, "U-shaped mowing"; launched 23 May 2026 — [T3](https://www.t3.com/home-living/garden/movas-new-budget-robot-mower-range-is-designed-specifically-for-small-gardens)
- MOVA is a Dreame sub-brand; the ViAX 250/300 use two cameras (no LiDAR), whereas the Dreame A1 is LiDAR-only ("relies on laser instead of camera and GPS"); the MOVA 600/1000 are the A1-derived models and the LiDAX Ultra 1200 is "technically identical in many respects to Dreame's A2" — [Notebookcheck (A1)](https://www.notebookcheck.net/Dreame-A1-in-review-Wireless-robotic-lawnmower-in-Porsche-design-relies-entirely-on-lasers-a-good-choice.862063.0.html); [Notebookcheck (Mova 1000)](https://www.notebookcheck.net/Little-brother-of-the-Dreame-A1-Pro-Inexpensive-LiDAR-robot-mower-Mova-1000-in-the-test.1019428.0.html)

### Inferences
- The brief's premise that the ViAX 300 is "derived from the Dreame A1 vision system" appears incorrect: the A1 is a LiDAR mower. The ViAX 300's closest Dreame sibling is the camera-only Dreame V1 series (search result mentioned "The V1 series navigates smaller lawns using only a camera"), but no source explicitly confirms platform sharing.
- At $999 the ViAX 300 sits exactly at the buyer's budget; the 3-year warranty is confirmed by both AU retailers.

### Gaps
- No Australian owner reviews were found on JB Hi-Fi, Good Guys or ProductReview.com.au for the ViAX 300 specifically (ProductReview only has a MOVA 1000 listing with one 1-star review).
- Harvey Norman's current price could not be verified (bot-check page).

## Multi-zone and pathway capability (zones, paths, surfaces, gates, return to dock)

### Takeaway
The manual confirms the ViAX 300 supports multiple zones connected by user-drawn "paths" (robot drives the path during mapping; it travels but does not mow on paths), with the explicit rules that both path endpoints must be on grass inside work areas, non-grass stone paths should be set as separate zones linked by paths, level changes over 4 cm need a ramp, and - critically for a nature strip - MOVA's safety instructions say "do not set work areas or transport paths across public pathways". No maximum path length, maximum zone count, or gate handling is published.

### Cited Findings
- Multi-zone: "If your lawn is separated by roads or you have several isolated lawns, you can tap Set zone in the app to continue creating work areas... Note: If your garden has stone paths, designate them as separate zones. Then draw linking paths so the robot can navigate between zones." — [Manual s5.3](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Paths: "For isolated zones, please create a path to connect them. Isolated zones without a path will be inaccessible to the robot. Note: By default, the robot only moves along the path without mowing the grass. Important: If your lawn is divided by passages higher than 4 cm, place an object with a slope equal in height to the passage (such as a ramp)." — [Manual s5.4](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Path endpoints: "Ensure the path starts and ends on grass-covered surfaces within the work area. Do not set either endpoint on non-grass surfaces." (i.e., the middle of a path may cross non-grass) — [Manual s5.4](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Dock outside the lawn: "If your charging station is not in the work area, a path should be created to connect it to the work area... Ensure one end of the path is on a grass-covered surface within the work area, and the other is directly in front of the charging station." — [Manual s5.4](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Paths are created by remotely driving the robot during mapping (mapping is done with the app's virtual joystick while walking within 5 m behind the robot) — [Manual s5.1](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf); reviewers describe the joystick mapping as "the hardest part" / "a pain in the royal butt" — [Daily Addict](https://www.dailyaddict.com.au/mova-viax-300-robot-lawn-mower-review/)
- Public pathways warning: "To prevent damage to the product and accidents involving vehicles and individuals, do not set work areas or transport paths across public pathways." and "If operating the product in public areas, place warning signs around the work area" — [Manual s1.1](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Sprinklers: "Avoid placing a connection channel where pop-up sprinklers are installed." — [Manual s1.3](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Minimum width: "For areas narrower than 60 cm, please set them as paths to allow the robot to pass through" — [Manual s5.1](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf); JB Hi-Fi lists minimum passage width 60 cm — [JB Hi-Fi](https://www.jbhifi.com.au/products/mova-viax-300-robotic-lawn-mower)
- Dual Map (alternative to paths): "designed for situations where the robot cannot autonomously travel between separate lawns"; with one charging station you must manually carry the robot and move the station between maps, otherwise it "might deplete its battery and prompt a charging failure since it can't locate the charging station"; a second charging station is an optional purchase — [Manual s5.6, s6.2](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Independent test: on a 200 m² test site made of two separate lawn sections "a path between the two lawn sections was mapped once and then used reliably", and the robot passed gaps narrowed to about 60 cm by a flower pot and a wooden bench — [smarthomeassistent.de test, 29 Aug 2026](https://www.smarthomeassistent.de/mova-viax-300-test-so-viel-maehroboter-fuer-nur-500-e/)
- Owner forum reports (search snippets only; forum not reachable): a ViAX 500/600 owner reported the mower stalling before a ~1 m gap between pillars with "failed to reach destination zone" about 1 in 10 attempts, and MOVA support replied that the specified minimum aisle clearance is 60 cm; a ViAX 300 owner reported small paving stones being treated as obstacles with no way to mark them ignorable — [MOVA forum thread (snippet)](https://forum.mova-tech.com/forum.php?mod=viewthread&tid=4870)
- Return to dock: robot returns via "Recharge" in app or control panel; troubleshooting for "Failed to return to the charging station" lists: obstacles, "Ensure there is adequate lighting and that the weather is clear (i.e., no rain or fog). Adverse weather may affect the robot's ability to return", correct map selected, a station present in the current map, else "Remote control the robot back to the charging station via the app" — [Manual s6.5, s12](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Docking uses a reflective film on the station ("Check if the reflective film on the charging station is dirty") and station must be level and in its mapped position — [Manual s12](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Owner report (snippet): ViAX 500 owner says the mower "stops about 2.5 metres short of the station most of the time and shows an error"; a ViAX 300 owner reported "Positioning failed" errors after two weeks with the robot "randomly stopping and refusing to return to the dock" — [MOVA forum (search snippets)](https://forum.mova-tech.com/index.php?fixedtab=1&mobile=no&navId=1)

### Inferences
- Back yard -> front yard -> nature strip as three zones with two connecting paths is within the documented feature set, provided each path begins and ends on grass and any kerb/step is under 4 cm or ramped. A path across a concrete side path or driveway is implied to be allowed (only endpoints must be grass), but MOVA does not explicitly say so for the ViAX.
- The nature strip is public land separated by a footpath: mowing it and routing a path across the footpath runs directly against MOVA's written safety instruction and would likely be argued as misuse in a warranty or liability dispute. The kerb to the road is also a drop-off/theft exposure.
- A closed gate would be seen as an obstacle; the path would return "Path obstructed" and the robot would not get through. For true unattended operation the side gate must stay open (or be removed) permanently.
- Because the camera is the sole positioning sensor, a long path over featureless concrete is a plausible failure point ("Robot is lost"/"Positioning is lost" errors); the ~50 m total route is well inside the 50 min runtime but there is no published maximum path length.

### Gaps
- Maximum pathway length, maximum number of zones/paths per map, and whether a path may run over a public footpath are not published for the ViAX 300. MOVA's "How to Create a Path That Meets Mapping Requirements" support article (https://movatech.zendesk.com/hc/en-us/articles/57067526856857) exists but returned 403.
- No source tests a ViAX 300 path across a driveway or footpath specifically.
- Gate behaviour is not covered by any source.

## Step/kerb, slope, passage width, obstacle avoidance and anti-stuck behaviour

### Takeaway
Rated limits: 4 cm obstacle/step clearance, 40% (22°) max slope (MOVA recommends under 25%), 60 cm minimum passage, tilt cut-off at 37°. Independent testing found obstacle avoidance excellent (44/44, nothing touched) but at least one reviewer had the mower get lost several times and need manual rescue; the manual's anti-stuck advice is largely "manually move the robot".

### Cited Findings
- "The robot can navigate slopes with an incline up to 40% (22°). However, for better mowing results, it is recommended to keep the slopes of work areas below 25% (14°)." — [Manual s5.1](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Obstacle/step: "climbs up to 4cm" — [T3](https://www.t3.com/home-living/garden/movas-new-budget-robot-mower-range-is-designed-specifically-for-small-gardens); "Obstacle height: up to 4 cm" — [JB Hi-Fi](https://www.jbhifi.com.au/products/mova-viax-300-robotic-lawn-mower); perimeter edges more than 4 cm above surrounding ground: keep robot 10 cm from edge during mapping — [Manual s5.1](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Tilt protection: "Robot tilted. The robot tilts more than 37°" -> robot locks, must be put back on flat ground and unlocked with OK button twice — [Manual s12](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Anti-stuck guidance ("Robot trapped"): remove obstacles; "Manually move the robot to a flat and open place inside the map"; fill holes; "Check if the surrounding grass is taller than 10 cm. You can adjust the obstacle avoidance height or use a push mower"; "If the robot is often trapped in this location, you can set it as a no-go zone." — [Manual s12](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Positioning loss ("Robot is lost"): clean front camera; "Manually move the robot to an open place inside the map"; or remote-control it back to the station via the app — [Manual s12](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Independent German test (Aug 2026): obstacle detection 44/44; none of a football, shovel, sprinkler+hose, toy horse, children's shoes, hedgehog dummy, solar lights or tree trunk was touched; "never fell off the small drop at the house entrance"; no stuck incidents, only brief occasional wheel spin; managed ~20% and ~45% test slopes "with some effort"; navigation grade 1.0 — [smarthomeassistent.de](https://www.smarthomeassistent.de/mova-viax-300-test-so-viel-maehroboter-fuer-nur-500-e/)
- Contrasting Swiss review (June 2026, 3/5 stars): camera+AI navigation "works reasonably well but left the mower lost several times. The author had to steer it back or carry it to the base"; "Occurred several times" for getting stuck; treats dandelions as obstacles so weeds had to be hand-trimmed first; no carry handle — [Bilanz.ch](https://www.bilanz.ch/enjoy/technik/rasenmaehroboter-von-mova-guenstiger-allrounder-fuer-kleine-gaerten/tb6kd2z)
- Mowerbotlab cites an independent European test (Basic Tutorials) finding the 40% slope claim optimistic, "smooth operation closer to 25%", and advises treating ViAX as "a flat-to-gently-sloped, small-footprint mower" — [Mowerbotlab, updated 20 Aug 2026](https://mowerbotlab.com/best/mova-robot-mower/)
- AU reviewer: mower "drove into a dip near the tap and hose and got itself out... mightily impressive" — [Daily Addict](https://www.dailyaddict.com.au/mova-viax-300-robot-lawn-mower-review/)
- Safety sensors: lift sensor, tilt sensor, front camera; "Do not operate the product in the presence of standing water in the work area" — [Manual s1, s12](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Drive: front-wheel drive with spiked wheels, no AWD — [smarthomeassistent.de](https://www.smarthomeassistent.de/mova-viax-300-test-so-viel-maehroboter-fuer-nur-500-e/); "Wheel type: Off-road" — [Manual s13](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)

### Inferences
- A standard Australian concrete kerb (typically 10–15 cm) exceeds the 4 cm limit; any transition from path to nature strip must be a flush grass/concrete join or a ramp.
- Over-cautious vision (dandelions, paving stones, overgrown plants treated as obstacles) means an unattended lawn that gets weedy between visits may increasingly be skipped or trigger stops.
- Every documented recovery for "trapped" or "lost" relies on a person being present. For an empty house this is the main operational risk.

### Gaps
- No published figure for how many self-escape attempts the robot makes before stopping, or whether it retries a path later.
- No Australian-conditions test (dry/brown kikuyu/buffalo grass, harsh summer sun) was found for the ViAX 300.

## Connectivity: Wi-Fi requirement, MOVA 4G Link Module, GPS tracking, subscription

### Takeaway
The ViAX 300 is a Wi-Fi 2.4 GHz + Bluetooth mower; MOVA explicitly instructs placing the dock in strong Wi-Fi. Remote control without home Wi-Fi requires the optional MOVA Link Module (4G eSIM + GNSS), which the manual lists as an optional spec for the ViAX 300 (LTE bands incl. B28A used in Australia), sold by Harvey Norman AU at $119 (1-year service) / $229 (3-year service) with renewal required afterwards; the module also unlocks off-map alarm and Google Maps real-time location.

### Cited Findings
- "Place the charging station on a level surface near the edge of the lawn and a power outlet. Place it in an area with a strong Wi-Fi signal." — [Manual s3.1](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- "Make sure that both the robot and your mobile device are within range of the same Wi-Fi network"; "You can also purchase the Link Module to remotely control the robot without Wi-Fi connection." — [Manual s4.3](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Spec table: Wi-Fi 2.4 GHz; Bluetooth 2400–2483.5 MHz; "Link service (optional): LTE-FDD B1/3/7/8/20/28A, LTE-TDD B38/40/41" and "GNSS (optional): GPS/GLONASS/BDS/Galileo/QZSS", both footnoted "Requires the installation of Link module" — [Manual s13](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Security features: Lift Alarm (robot locks and alarms); "Off-Map Alarm... (This function requires installation of Link Module.)"; "Real-Time Location: With Link Module, you can view the current location of the robot in Google Maps"; Human Presence Detection Alert; "Garden Guardian: view a live video feed from the robot's front camera"; Patrol mode; PIN/Child Lock — [Manual s7.7](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- MOVA support article "4G Link Module Related Issues" lists applicable models including "ViAX 250/300/500/600" and says the 4G Link service "will be automatically activated" after power-on and ensures "real-time connectivity between the app and the robot even without Wi-Fi"; the module "includes a built-in GPS module that can locate the robot" (search snippets; page returned 403) — [MOVA Zendesk](https://movatech.zendesk.com/hc/en-us/articles/57407526856857-4G-Link-Module-Related-Issues)
- Harvey Norman AU: "MOVA Lawn Mower 1 Year Link Module" $119, "equipped with an eSIM card and GPS", includes a year of Link Service "with recharging required for continued service after the initial period", compatibility "MOVA Mower 600, Mower 1000, ViAX Series, LiDAX Ultra Series"; a 3-year version is $229 (search snippets; pages bot-blocked) — [Harvey Norman 1-year](https://www.harveynorman.com.au/mova-lawn-mower-1-year-link-module.html); [Harvey Norman 3-year](https://www.harveynorman.com.au/mova-lawn-mower-3-year-link-module.html)
- Coolblue (NL) lists as a con: "Can only be controlled via the app when nearby" and an owner complained "anti-theft requires an extra module" — [Coolblue](https://www.coolblue.nl/en/product/980043/mova-viax-300.html)
- Bilanz: "No cellular module [as standard], so the garden needs full WLAN coverage" — [Bilanz.ch](https://www.bilanz.ch/enjoy/technik/rasenmaehroboter-von-mova-guenstiger-allrounder-fuer-kleine-gaerten/tb6kd2z)
- Live camera and theft alarm "require the mower to be switched on, connected to the app, and powered" — [Daily Addict](https://www.dailyaddict.com.au/mova-viax-300-robot-lawn-mower-review/)
- Good Guys lists "AirTag storage" among safety features (a slot for an Apple AirTag) — [The Good Guys](https://www.thegoodguys.com.au/mova-viax-300-robotic-lawn-mower-010901aa000352)
- Mapping requires the phone to be near the robot (Bluetooth and walking within 5 m) — [Manual s5](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)

### Inferences
- For an empty house with no NBN/Wi-Fi, the Link Module is effectively mandatory for remote monitoring, scheduling changes, alerts and GPS tracking. Budget ~$999 + $119 (1 yr) or $229 (3 yr), and expect a renewal fee after the included period (amount not published).
- LTE band B28A (700 MHz) and B3/B7 are the main Australian 4G bands, so the module's radio should work on AU networks, but MOVA does not publish an Australian carrier/eSIM statement.
- Note from the manual that Wi-Fi is also needed for initial pairing and firmware updates; the dock itself has no network hardware - the connectivity is in the robot (and the Link Module plugs into the robot), so the robot can be reached as long as it has 4G signal.

### Gaps
- Renewal price for Link Service after year 1/3, data limits, and the eSIM's Australian carrier were not found.
- Whether the Link Module installed in a ViAX 300 is supported on Australian networks is only implied (bands + AU retail listing), not stated by MOVA.
- Whether a cheap travel-router/4G hotspot at the dock is a supported alternative is not addressed by MOVA.

## Night mowing and low light

### Takeaway
The ViAX 300 is a daylight mower: the manual repeatedly requires "adequate lighting" and "sufficient light" for mapping, mowing, positioning and return-to-dock, lists "low light may interfere with the robot's positioning", and no headlight exists; MOVA markets day-and-night mowing only on the LiDAR-equipped LiDAX Ultra models.

### Cited Findings
- Before mapping: "The weather is clear and dry, with sufficient light." — [Manual s5](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Before mowing: "ensure that the weather is clear and dry, and that there is adequate lighting." — [Manual s6.1](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Troubleshooting "Weak positioning signal": "Heavy rain or low light may interfere with the robot's positioning. The robot will resume operation once the positioning signal is restored." Boundary detection during auto-mapping: "Ensure that the lighting conditions are suitable, neither too bright nor too dim." — [Manual s12](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Return/dock failures: "Ensure there is adequate lighting and that the weather is clear (i.e., no rain or fog)." — [Manual s12](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- No headlight appears in the parts diagram or specification table (only an "Indicator light on the camera" LED) — [Manual s2, s13](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- T3 launch coverage: only the LiDAX Ultra 800 is described as navigating "both day and night"; no night capability is claimed for ViAX — [T3](https://www.t3.com/home-living/garden/movas-new-budget-robot-mower-range-is-designed-specifically-for-small-gardens)
- Neither the smarthomeassistent nor Bilanz tests covered night operation — [smarthomeassistent.de](https://www.smarthomeassistent.de/mova-viax-300-test-so-viel-maehroboter-fuer-nur-500-e/); [Bilanz.ch](https://www.bilanz.ch/enjoy/technik/rasenmaehroboter-von-mova-guenstiger-allrounder-fuer-kleine-gaerten/tb6kd2z)

### Inferences
- Schedules must fall within daylight hours; the "neither too bright nor too dim" wording suggests harsh midday Australian sun could also degrade boundary detection, so mid-morning/late-afternoon windows are the safe choice.
- A mow that runs into dusk risks a "lost" robot stranded on the lawn overnight.

### Gaps
- No source quantifies the minimum lux or how early/late the ViAX 300 will operate; no test of bright-sun or dry-brown-grass performance was found.

## Rain handling, scheduling, auto-return, dock power, garage/cover

### Takeaway
Rain Protection works from the weather forecast (robot returns/stays docked if rain is forecast, with a user-set rain delay) - one tester also saw it stop when actual rain hit; two weekly schedules are auto-created and are editable per zone/map; the dock runs from a 100–240 V AC adapter (20 V DC, 1.5/3 A) and must be on level ground with 1 m clearance; MOVA sells a "Garage Max" for ViAX/LiDAX at Harvey Norman for $229 (snippet-level evidence).

### Cited Findings
- "7.5 Rain Protection: ... you can enable Rain Protection ... [the robot] returns to the charging station if rain is forecast. You can set the rain delay time in the app. Note: Mowing wet grass can damage your lawn." — [Manual s7.5](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Bilanz: "No rain sensor. It uses internet weather forecasts instead and skips mowing when rain is forecast for its location. The author considers this very imprecise." — [Bilanz.ch](https://www.bilanz.ch/enjoy/technik/rasenmaehroboter-von-mova-guenstiger-allrounder-fuer-kleine-gaerten/tb6kd2z); contrasted by smarthomeassistent: "No visible rain sensor was found, but the test found that the robot detects rain and interrupts mowing." — [smarthomeassistent.de](https://www.smarthomeassistent.de/mova-viax-300-test-so-viel-maehroboter-fuer-nur-500-e/)
- Frost protection: pauses and returns to dock below 6 °C, resumes above 11 °C — [Manual s7.6](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Scheduling: "After the first map is completed, the robot automatically creates two weekly mowing schedules"; modes: All-Area, Zone, Edge, Spot, Manual; per-map schedules — [Manual s7.1, s7.3](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Custom Charging Period: "the robot keeps a safe battery level when idle and fully charges only during the designated charging period" — [Manual s7.8](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Dock siting: level ground, near power outlet, strong Wi-Fi; "Keep at least 1 m of free space with no obstacles to the left, right and in front of the charging station"; mow tall grass near the dock first; not within 60 cm of combustible material; not where standing water collects; RCD "tripping current of 30 mA" required — [Manual s1, s3.1](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Power: charger models MPAM10/MPAM20, input 100–240 V AC, output 20 V DC 1.5 A/3 A; charging station MCV20 input 20 V DC; power supply IP67, station IPX4 — [Manual s13](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Charging time 45 min (when the robot auto-returns at low battery); 50 min mowing per charge; battery charging fails below 6 °C or above 45 °C; long-term storage charge every 6 months — [Manual s13, s9](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- Garage: Harvey Norman AU "Mova Robot Lawn Mower Garage Max ... designed for compatibility with the ViAX and LiDAX series", $229 (search snippet; page bot-blocked) — [Harvey Norman](https://www.harveynorman.com.au/mova-robot-lawn-mower-garage-max.html); JB Hi-Fi's $139 MOVA garage is for the Mova 600/1000 — [JB Hi-Fi garage](https://www.jbhifi.com.au/products/mova-robotic-lawn-mower-garage)
- Auto-return: robot returns at low battery (<=10% warning) and after completing tasks; "Robot will automatically turn on when it docks" — [Manual s4, s12](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)

### Inferences
- Max draw is roughly 30–60 W while charging; standby is negligible, so an outdoor weatherproof GPO on an RCD circuit is all that is needed. The adapter is IP67 but the dock is only IPX4 (splash), supporting the case for a garage.
- At 50 min per charge the mower can cover the 250 m² target in roughly two to three cycles per session; with "Standard 300 m²/day" rating the whole property fits inside one day's work.

### Gaps
- No MOVA statement on how the forecast-based Rain Protection determines location (phone vs robot GPS) - relevant because the phone will be elsewhere for a remote property.
- Garage Max price/compatibility is from a search snippet only.

## Expert and owner reviews: scores, quotes, recurring complaints

### Takeaway
Expert reviews are mostly positive on navigation, obstacle avoidance, quietness and value (BHG AU 8.5/10, smarthomeassistent 1.4 "very good" and 4th of 15, Coolblue owners 4.7/5 from 9) but consistently fault edge cutting (a strip is left; edge-offset setting ignored), manual joystick mapping, and cut height adjusted only on the unit; the only sceptical review (Bilanz 3/5) reports the mower getting lost/stuck several times, and forum snippets report dock-return and "positioning failed" errors. Several AU reviews carry sponsorship markers.

### Cited Findings
- Better Homes & Gardens AU (Livia Gamble, 14 Sept 2026, page carries a Mova sponsor logo): 8.5/10; Wi-Fi connected first try; mapping by remote then "a second autonomous pass"; avoided a clothesline; "Inconsistent edge cutting in one area, possibly because overgrown plants were detected as obstacles"; verdict "For a flat, straightforward lawn, absolutely yes", "hard to fault at the price" — [BHG AU](https://www.bhg.com.au/shopping/mova-viax-300-review/)
- Daily Addict AU (Karen Lawson, 23 Nov 2026): "The mapping is a pain in the royal butt"; took three attempts to close the boundary; many app functions locked until battery >50%; "Edge mowing is on, but the mower does not reach the edges, so manual tidy-up is needed"; got itself out of a dip; "I come in terrified and leave rather charmed" — [Daily Addict](https://www.dailyaddict.com.au/mova-viax-300-robot-lawn-mower-review/)
- smarthomeassistent.de (29 Aug 2026): overall 1.4, value 1.0, navigation 1.0, mowing 2.5; edge cut 1/5, wall-edge cut 0/5; "ignored the 15 cm edge overlap setting and the 0 cm setting, keeping a wide distance from edges"; automatic mapping failed so both zones were mapped manually; "Interim charging needed at 200 m²"; verdict "Top 3 bei der Navigation, Luft nach oben bei der Technik"; "ideal for gardens with multiple zones, narrow passages, and toys on the lawn" — [smarthomeassistent.de](https://www.smarthomeassistent.de/mova-viax-300-test-so-viel-maehroboter-fuer-nur-500-e/)
- Bilanz.ch (Marc Kowalsky, 15 June 2026): 3/5 "nice to have", the "Fiat Panda" of robot mowers; lost several times, had to be carried back; dandelions treated as obstacles; edge "not perfect but reasonably clean" with 15 cm outward offset; app "very good"; images labelled "PR" — [Bilanz.ch](https://www.bilanz.ch/enjoy/technik/rasenmaehroboter-von-mova-guenstiger-allrounder-fuer-kleine-gaerten/tb6kd2z)
- Coolblue NL owners: 4.7/5 from 9 reviews (7x5*, 2x4*); complaints: anti-theft needs extra module, "adjusting mowing zones can take time", voice announcements take getting used to — [Coolblue](https://www.coolblue.nl/en/product/980043/mova-viax-300.html)
- Ranked10 UK aggregate: 4.2 stars from 58 ratings (page now returns HTTP 410; figure from search snippet) — [Ranked10](https://www.ranked10.co.uk/garden/best-robot-lawn-mower/mova-viax-300)
- Mowerbotlab (Aug 2026): no formal score; "a good shortlist entry for small, cut-up yards with gates and narrow connectors", slope claim "optimistic" — [Mowerbotlab](https://mowerbotlab.com/best/mova-robot-mower/)
- Owner forum snippets (MOVA forum, newest ~7 months old): ViAX 300 "Positioning failed" after two weeks; ViAX 300 stays "locked" after stop/resume until power-cycled; ViAX 500 stops 2.5 m short of dock; paving stones treated as obstacles — [MOVA forum](https://forum.mova-tech.com/index.php?fixedtab=1&mobile=no&navId=1)
- TechRadar's MOVA content is labelled "Sponsor Content Created With MOVA" — [TechRadar](https://www.techradar.com/home/smart-home/robot-pool-cleaning-lawn-mower-mapping-lidar-mova)
- Cut-height adjustment is manual via a knob under the lid and MOVA recommends pre-mowing grass taller than 10 cm — [BHG AU](https://www.bhg.com.au/shopping/mova-viax-300-review/); [Manual s6.1](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)

### Inferences
- The recurring complaints (edge strip left, over-cautious vision, occasional lost/positioning errors, dock-approach failures) are the ones that matter most for an unattended property because they either require a person to finish the job (edges) or to rescue the robot.
- The two AU reviews are first-party-friendly (sponsor logo; free review unit implied) and neither tested multi-zone paths, slopes or long-term reliability.

### Gaps
- No reviews found from Gizmodo, Tom's Guide, TechRadar (editorial), Trusted Reviews or Pocket-lint for the ViAX 300; no Reddit r/robotmowers threads, Whirlpool threads, ProductReview.com.au listing, or YouTube transcripts for the ViAX 300 were surfaced by search. Amazon DE/AU owner reviews were not found in search results; Alza.cz reviews returned 403.
- No source addresses vision performance on dry/brown Australian grass or in harsh summer sun.

## Warranty and Australian support reputation (MOVA / Dreame)

### Takeaway
Both AU retailers list a 3-year manufacturer warranty; MOVA AU runs a 7-day phone line (1800 961 816) and quotes 7–14 business-day repairs, and is reported to be building its own Australian service operation. Dreame's Australian support record on ProductReview/Trustpilot is poor (slow replies, $99 inspection fees), but no ViAX-specific Australian warranty cases were found.

### Cited Findings
- 3-year manufacturer's warranty — [JB Hi-Fi](https://www.jbhifi.com.au/products/mova-viax-300-robotic-lawn-mower); [The Good Guys](https://www.thegoodguys.com.au/mova-viax-300-robotic-lawn-mower-010901aa000352); "3 year guarantee" also at Currys UK — [Currys](https://www.currys.co.uk/products/mova-viax-300-cordless-robotic-lawn-mower-black-10301113.html)
- MOVA AU help page: covers functional failures and manufacturing defects; excludes accidental damage, improper voltage, unauthorised repair/disassembly; "Most warranty repairs take 7 to 14 business days from receipt"; phone 1800-961-816 Mon–Sun 9am–6pm incl. public holidays; email support.au@mova-tech.com — [MOVA AU](https://au.mova.tech/pages/mova-help-products-and-warranty)
- Manual: "Battery damage caused by over-discharge is not covered by the limited warranty" (charge every 6 months in storage) — [Manual s9](https://media.hornbach.de/hb/ownersmanual/as.178631727.pdf)
- ChannelNews: MOVA "introducing a global three-year warranty and developing its own service operation in Australia"; warranty/service "will be closely watched as the installed base grows" — [ChannelNews](https://www.channelnews.com.au/mova-targets-australian-growth-with-broad-retail-push-and-expanded-smart-home-range/)
- Dreame AU support complaints on ProductReview.com.au: "Dreame customer service wants $99 to even look at it"; "Dreame take two to three weeks between each email"; one positive: "Dreame Australia were fantastic" — [ProductReview Dreame](https://www.productreview.com.au/listings/dreame-technology)
- ProductReview.com.au MOVA 1000 listing: 1 review, 1.0 stars, NSW buyer "still have not managed to get it fully operating" after 5 days — [ProductReview MOVA 1000](https://www.productreview.com.au/listings/mova-1000-robot-lawn-mower)
- Grey-market MOVA units are "geoblocked and not covered by warranty, support or firmware updates" — [CyberShack](https://cybershack.com.au/cleaning/mova-z60-ultra-complete-robovac-with-roller-mop-clean-that-can-be-seen-review)

### Inferences
- Buying from JB Hi-Fi/Good Guys gives Australian Consumer Law recourse against the retailer regardless of MOVA's own process - a meaningful hedge given Dreame's support reviews.

### Gaps
- No MOVA Australia-specific warranty policy text for mowers (battery term, Link Module term) was retrieved; the policy page link on au.mova.tech was not fetched.

## Secondary: Ecovacs GOAT O600 RTK connectivity (Wi-Fi vs Bluetooth, remote use, 4G)

### Takeaway
The GOAT O600 RTK has both Bluetooth (setup/mapping/manual drive) and 2.4 GHz Wi-Fi (day-to-day app control, including remote check-in); the manual states a home Wi-Fi network is required for operation, and no 4G/cellular option for the O600 was found (Ecovacs' only cellular module is listed for the GOAT G1-800).

### Cited Findings
- Manual (via manualslib): "The router must have its 2.4 GHz band enabled, and the GOAT and your phone must be on the same 2.4 GHz network. A home Wi-Fi network is required for operation."; Bluetooth must be on for setup with the phone within 10 m; mower binds to one app account — [Ecovacs O600 RTK manual p.15](https://www.manualslib.de/manual/1587310/Ecovacs-Goat-O600-Rtk.html?page=15)
- Ecovacs FAQ: "during the mapping process, the GOAT and the App are only connected via Bluetooth"; mapping resumes after reconnecting by Bluetooth — [Ecovacs FAQ](https://help.ecovacs.com/uk/support/faq-detail?id=1560)
- Ecovacs AU store: AUD $1,099; "check in remotely or take manual control from your phone"; 45% (24°) slope; connectivity not itemised — [Ecovacs AU](https://www.ecovacs.com/au/shop/goat-robotic-lawn-mower/goat-o600-rtk)
- JB Hi-Fi AU: regular $1,299, sale $1,099, "Not available"; 2-year manufacturer's warranty; "0.7 m narrow-path passability"; Wi-Fi/Bluetooth spec fields blank; 4G not mentioned — [JB Hi-Fi O600](https://www.jbhifi.com.au/products/ecovacs-goato600-rtk-robot-lawn-mower)
- Ecovacs UK cellular module: "Compatible with ECOVACS GOAT G1-800" only, £83.90; O600 RTK not listed — [Ecovacs UK cellular module](https://www.ecovacs.com/uk/shop/accessories/cellular-module)
- Manual spec table p.33: model MR2509, 600 x 400 x 263 mm, 10.4 kg, 21 V, 600 m², 19 cm cut, 3–8 cm height, ~55 min charge, 58 dB(A) — [manualslib p.33](https://www.manualslib.de/manual/1587310/Ecovacs-Goat-O600-Rtk.html?page=33)

### Inferences
- Like the ViAX 300, the O600 RTK needs home Wi-Fi at the property for any remote use; unlike MOVA, Ecovacs offers no documented 4G add-on for this model, so for a house with no internet the MOVA Link Module is a differentiator in MOVA's favour.
- The O600's RTK base station also needs power and open sky, adding a second installation constraint absent on the camera-only ViAX.

### Gaps
- The O600 RTK's English spec table page listing connectivity was not retrieved; Wi-Fi/Bluetooth is confirmed from the manual's setup text rather than a spec row.
- Ecovacs AU warranty length was not stated on its page (JB Hi-Fi says 2 years).
