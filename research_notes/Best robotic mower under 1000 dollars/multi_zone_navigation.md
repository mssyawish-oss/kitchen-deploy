# Multi-zone navigation: can an entry-level robot mower (AUD ~$600–1,300, sold in AU) travel unattended back yard -> front yard -> nature strip and dock itself?

Context for the writer: the user's revised requirement is that the mower runs at an EMPTY house. Manual carry-over is NOT acceptable. The pass/fail criterion used below is "can it leave the dock, mow zone A, drive itself over a non-grass connector (concrete path / driveway / footpath, possibly through a gate) to zones B and C, and return to the dock unaided". Research date: 28 Dec 2026. Prices are snapshots from the cited pages and move weekly.

## Summary verdict table (pass/fail on autonomous multi-zone travel)

| Model (AU retail, cited) | Nav tech | Autonomous travel between separated zones? | Published connector limit | AU price seen | Verdict for this use case |
|---|---|---|---|---|---|
| Segway Navimow i105 / i108 | RTK + camera (VisionFence) | YES – "channels" | width > 1 m; no published max length; 40 cm high x 100 cm wide for gates/passages | i105 A$1,799 (Navimow AU, Good Guys); i108 A$2,199 (Harvey Norman) | PASS on capability; over budget at RRP |
| Ecovacs GOAT O600 RTK / O800 RTK | RTK + camera | YES – "paths" (auto-generated or drawn) | passable width > 1.2 m (manual); up to 3 paths between any two zones; no published max length | O600 RTK A$1,299 (JB Hi-Fi, Good Guys), A$1,087 Boxing Day at Good Guys | PASS on capability; only RTK model found at/under ~A$1,300 at a major retailer |
| Mammotion Yuka mini 600 / 800 | RTK (NetRTK) + camera | YES – "mowing channels", up to 15 zones | no published max length or width found | A$1,499 / A$1,899 (Mammotion AU); stocked by Harvey Norman | PASS on capability; slightly over budget |
| Eufy E15 / E18 | Camera-only (vision) | YES – "Multi-Zone Pathway" | pathway 1–60 m, flat and fully passable; 1 map per base station (E15/E18) | A$2,999.99 RRP (eufy AU); deals ~A$2,190 | PASS on capability; well over budget |
| Dreame A1 / A1 Pro | 3D LiDAR (OmniSense) | YES – "Set Path" connects isolated zones | passages >= 1.5 m wide; no published max length | A1 sale A$1,499 (dreame.com.au); A1 Pro A$2,999 JB Hi-Fi, A$2,066.99 Bunnings marketplace | PASS on capability; price volatile |
| Worx Landroid Vision (WR213E 400 m², WR305EA 500 m²) | Camera-only + RFID tags (WR305EA adds RTK) | PARTIAL – RFID "passages" between zones | path between zones must be < 6 m, steps < 3 cm | WR305EA A$1,699 (Bunnings special order) | FAIL for a 50 m route |
| Worx Landroid (wire, WR140E/WR149E) | Boundary wire | NO for separated lawns – multi-zone is for ONE continuous wire loop | corridor 15 cm–60 cm; "may not be ideal for separated zones" | Bunnings lists WR140E/WR149E (price not captured) | FAIL |
| Gardena Sileno minimo 250/500 | Boundary wire (+ guide wire) | NO – separate areas need an "independent boundary wire" (carry) | passage 60 cm wire-to-wire with guide wire | A$999 (Bunnings Trade, minimo 250) | FAIL |
| Husqvarna Automower Aspire R4 | Boundary + mandatory guide wire | NO – "secondary area" requires manual move, no auto return | boundary wire max 300 m, guide loop max 150 m | AU price not captured (Husqvarna AU page 404) | FAIL |
| Bosch Indego S+ | Boundary wire, "MultiArea" | NO – MultiArea = second dock + owner carries mower | – | No AU availability found | FAIL / not sold in AU |
| Ozito PXC Freelexo CAM 18V / Greenworks | Camera | Unknown – Bunnings "coming soon", no specs | – | – | Not assessable |

## Key question 1: Which models support a dock in one zone and autonomous travel across a non-grass path to another zone, and what is the maximum path length?

### Takeaway
Every RTK or LiDAR mower in this class (Navimow i-series, Ecovacs GOAT O-series, Mammotion Yuka mini, Dreame A1) and the camera-only Eufy E15/E18 let you draw a virtual connecting path ("channel"/"path"/"pathway") that the mower drives along without mowing, including over hard surfaces; only Eufy publishes a hard maximum length (60 m). Worx Landroid Vision's RFID method is capped at 6 m, and all boundary-wire models (Gardena, Husqvarna R4, wire Landroid, Bosch Indego) cannot autonomously reach a physically separated lawn at all.

### Cited Findings
- Navimow i-series manual: "A channel can connect two separate zones, or connect a lawn edge to the charging station"; manual channel creation is needed when the charging station is "more than 1 m (3.3 ft)" from the lawn edge; "The channel that you choose to let the mower pass through should be wider than 1 m (3.3 ft)". No maximum channel length is stated. — [Navimow i Series manual (ManualsLib mirror, p.30)](https://manualslib.fr/manual/824766/Segway-Navimow-I-Serie.html?page=30)
- Navimow i105 Australian page: you can "draw channels to link zones" and the mower "can cross channels without losing accuracy when the signal is weak"; passages/fences/small gates must be "at least 40 cm high and 100 cm wide". Price A$1,799. — [au.navimow.com i105](https://au.navimow.com/collections/all/products/navimow-i105a-robot-lawn-mower)
- Navimow i105 EU page: "draw safe channels to connect multiple zones" and "avoid obstacles without fear of weak signal within channels". — [navimow.segway.com i105](https://navimow.segway.com/collections/all/products/navimow-i105)
- Navimow H-series page describes channels generically: "Connect different mowing zones by creating channels through which Navimow can pass freely." — [Navimow H series](https://navimow.segway.com/pages/navimow-h)
- A reviewer of the i105 notes that "a channel is required if the dock isn't within the mowing area itself" and that the app's channel instructions were brief. — [Engadget via search summary](https://www.engadget.com/segways-robot-mower-spared-me-from-my-least-favorite-chore-163659951.html)
- An i105 long-form review says the mower "follows the channel between zones to access isolated patches, climbs small ramps, and negotiates short steps if the grade is modest" in a split front/back layout; a separate 3-month i105N test says it "handles the transition from pavement to grass smoothly". — [EasyLawnMowing i105 review](https://www.easylawnmowing.com/navimow-i105-rtk-review-black-friday-2025/); [Tinman Reviews i105N](https://tinmanreviews.com/segway-navimow-i105n-review/)
- Ecovacs GOAT O800 RTK manual (new zones and connecting paths section): "A path is intended to connect two separate zones or to connect the edge of a lawn to the charging station"; "Make sure the passable width of the path for GOAT is greater than 1.2 m"; "GOAT can automatically generate a path when leaving from inside a zone and reaching another zone" and the path can be edited in the app. No max length stated. — [GOAT O800 RTK manual p.93 (ManualsLib FR mirror)](https://www.manualslib.fr/manual/937901/Ecovacs-Goat-O800-Rtk.html?page=93)
- Ecovacs FAQ "How many channels can there be between each two zones?" (updated 2025-02-21): "Three." — [Ecovacs help FAQ 2116](https://help.ecovacs.com/global/support/faq-detail?id=2116)
- Ecovacs O-family marketing: "able to go through the path as narrow as 0.7m"; manual says narrow passage minimum "greater than 0.75m". — [Ecovacs UK O800 RTK](https://www.ecovacs.com/uk/goat-robotic-lawn-mower/goat-o800-rtk); [O800 RTK manual p.23](https://www.manualslib.fr/manual/937901/Ecovacs-Goat-O800-Rtk.html?page=23)
- GOAT O600 RTK at The Good Guys: A$1,087 (Boxing Day deal "ends 06/01/27"), 600 m², "narrow passages as small as 70cm", slopes up to 45%, 19 cm cut, IPX6, "Bluetooth and the ECOVACS HOME App"; the retailer FAQ warns "tighter gaps or solid barriers can still block access between zones". — [The Good Guys O600 RTK](https://www.thegoodguys.com.au/ecovacs-goat-o600-rtk-robotic-lawn-mower-goat-o600-rtk); JB Hi-Fi lists A$1,299 — [JB Hi-Fi O600 RTK](https://www.jbhifi.com.au/products/ecovacs-goato600-rtk-robot-lawn-mower)
- Mammotion Yuka mini (AU page): "Up to 15 Mowing Zones Management, Whether Front Yard or Backyard"; Yuka mini 600 A$1,499, 800 A$1,899; slopes "up to 50% (27°)"; box includes RTK antenna and 5 m RTK extension cable. — [au.mammotion.com Yuka mini](https://au.mammotion.com/products/yuka-mini-robot-lawn-mower)
- Mammotion Yuka mini 2 page: in Auto Mapping it "can automatically explore and map up to five consecutive zones ... intelligently identifying the paths between zones as 'mowing channels'". — [Mammotion Yuka mini 2](https://mammotion.com/pages/yuka-mini-vision)
- Harvey Norman stocks the Yuka mini 600 and 800 (pages exist; price not readable because of a bot-check). — [Harvey Norman Yuka mini 600](https://www.harveynorman.com.au/mammotion-yuka-mini-600-robot-lawn-mower.html)
- An owner review on a Mammotion listing says the Yuka mini "can navigate through my driveway and cars without difficulty" (single anecdote). — [Mammotion Yuka mini page via search](https://mammotion.com/pages/yuka-mini)
- Eufy: "Multi-Zone Pathway: Set up a Multi-Zone Pathway if the distance between lawns is ≤60 m"; E-series page "The connection path can be up to 60m". — [eufy NZ E15](https://www.eufy.com/nz/products/eufy-e15-robot-lawn-mower); [eufy E-series](https://www.eufy.com/eu-en/robot-lawn-mower-e-series)
- Eufy support: "The E15 and E18 Robot Lawn Mowers only support the creation of 1 map per base station"; "If you have multiple lawns that are adjacent but not connected, you can use the Multi-Zone Pathway feature to plot multiple lawns on one map"; cumulative area E15 < 800 m². — [eufy support: maps](https://service.eufy.com/article-description/How-many-maps-can-the-E15-E18-and-E15Gen2-Robot-Lawn-Mowers-support-Are-they-capable-of-working-on-multiple-lawns)
- Reviewers confirm E15 pathway use across concrete: Tom's Guide "needed to manually set a route for it to cross over a central concrete pathway"; AndroidGuys "my yard is fully segmented by my concrete driveway and I had to set a 'cross-zone' pathway". — [Tom's Guide E15](https://www.tomsguide.com/home/gardening/eufy-e15-robot-lawnmower-review); [AndroidGuys E15](https://androidguys.com/reviews/eufy-robot-lawn-mower-e15-review)
- Eufy E15 AU RRP A$2,999.99 — [eufy AU E15](https://www.eufy.com/au/products/t28801a1); JB Hi-Fi and Harvey Norman list it (price not captured) — [JB Hi-Fi E15](https://www.jbhifi.com.au/products/eufy-e15-robot-lawn-mower); expired deal A$2,190 — [OzBargain](https://www.ozbargain.com.au/node/940067)
- Dreame A1 Pro manual: "For isolated zones, you must create a path to connect them"; "Ensure passages are at least 1.5 meters wide"; the robot drives along paths but does not mow them; if the station is outside the work area a connecting path must overlap the work area by >= 1 m and end < 0.2 m in front of the station. — [Dreame A1 Pro manual](https://www.manualslib.tech/guide/1005914/dreame-a1-pro-manual.html)
- Dreame A1 AU: dreame.com.au shows A1 at A$1,499 sale (was A$2,999); A1 Pro A$2,999 at JB Hi-Fi, A$2,066.99 Bunnings marketplace, A$2,422 Appliances Online. — [dreame.com.au A1](https://dreame.com.au/products/dreame-robotic-mower-a1); [JB Hi-Fi A1 Pro](https://www.jbhifi.com.au/products/dreame-a1-pro-robotic-lawn-mower); [Bunnings A1 Pro](https://www.bunnings.com.au/dreame-a1-pro-robotic-lawn-mower_p1192980)
- Worx Landroid Vision RFID multi-zone: each unit ships with two RFID tags; "The path between zones is shorter than 6 m"; steps along the path "lower than 3 cm"; the mower "moves in a straight line" between tags and may fail "if it hits boundary stones or obstacles". — [Worx wiki: Vision multi-zone RFID](https://wiki.worx.com/en/Landroid-Vision-Installation-Setup-and-Usage/Multi-Zone-Setup-with-RFID-tags-f35b)
- Worx Landroid Vision WR305EA (500 m², RTK + vision) A$1,699 special order at Bunnings; WR213E Vision 400 m² also listed. — [Bunnings WR305EA](https://www.bunnings.com.au/worx-landroid-vision-ai-cloud-rtk-wireless-500m2-robot-lawn-mower-wr305ea_p1197004); [Bunnings WR213E](https://www.bunnings.com.au/worx-landroid-vision-ai-wireless-400m-robot-lawn-mower-wr213e_p1245944)
- Bosch Indego "MultiArea" (Indego S+): one mower covers separated gardens only by adding a second base station and the owner carrying the mower. — [Bosch press release](https://www.bosch-presse.de/pressportal/de/en/more-comfort-thanks-to-multiarea-function-autonomous-lawn-care-of-multiple-garden-areas-with-the-indego-s-169412.html)
- Bunnings AU lists an Ozito "PXC FREELEXO CAM 18V" robot mower as coming soon (camera-based, up to 500 m²), no price or multi-zone specs; no Greenworks robot mower found at an AU major retailer. — [Bunnings Ozito guide via search](https://www.bunnings.com.au/diy-advice/diy-skills/tools-equipment/guide-to-selecting-the-right-cordless-lawn-mower-with-ozito)

### Inferences
- For a ~50 m connector the only class that is documented to work is virtual-path (RTK/LiDAR/vision) mowers. Eufy's 60 m cap is the tightest published limit and still covers the user's route; Navimow, Ecovacs, Mammotion and Dreame publish no cap, so a 50 m channel is plausible but unverified by a manufacturer figure.
- At or under ~A$1,300 at Good Guys/JB Hi-Fi/Harvey Norman, the only RTK multi-zone unit found is the Ecovacs GOAT O600 RTK (A$1,087–1,299). Navimow i105 (A$1,799) and Yuka mini 600 (A$1,499) exceed the stretch budget at RRP; both are frequently discounted but no current AU discount was captured.
- Worx Vision's 6 m RFID limit and wire-based systems rule them out for this layout regardless of price.

### Gaps
- No manufacturer publishes a maximum channel/path length for Navimow i-series, Ecovacs GOAT O-series, Mammotion Yuka mini or Dreame A1. Forum reports of channels > 30 m were not found.
- Could not read the Mammotion Yuka mini manual (file too large) to confirm channel width/length rules.
- Harvey Norman and JB Hi-Fi pages for Navimow i105, Yuka mini and Eufy E15 did not render prices (bot-check / 404), so retail prices come from Good Guys, Bunnings, manufacturer AU stores and Harvey Norman search snippets only.

## Key question 2: For boundary-wire models, how is a multi-zone layout wired, and does it work across a concrete driveway or path?

### Takeaway
Wire mowers can only "multi-zone" within one continuous loop joined by a corridor (wire laid side-by-side); a physically separated lawn (across a driveway/footpath) is a "secondary area" that requires the owner to carry the mower and start it manually, with no automatic return to dock. Wire can be laid in paving joints or under a path (<= 5 cm), but the mower must still be able to drive the corridor, which rules out a public footpath/kerb.

### Cited Findings
- Worx wire Landroid multi-zone: "All zones must connect to the charging station with the same boundary wire"; wire segments between zones "should be laid side by side to form a continuous loop"; corridor ~15 cm wide (Zone Keeper corridor <= 60 cm, >= 1 m long); walkway "should be level with the lawn"; place wire "in gaps between tiles or beneath a path (no deeper than 5 cm)"; the multi-zone feature "may not be ideal for separated zones" — alternatives are "manual repositioning or a second charging station in the second zone". — [Worx wiki: Classic multi-zone](https://wiki.worx.com/en/Landroid-Classic-Installation-Setup-and-Usage/Multi-Zone-Setup)
- Gardena: "If the work area consists of two areas between which the Robotic Lawnmower cannot move freely, it is advisable to create a secondary area by laying an independent boundary wire"; narrow passage minimum 60 cm wire-to-wire (CorridorCut with guide wire), 1.5 m without guide wire; Sileno minimo max slope 25%, Sileno city 35%. — [Gardena INT FAQ](https://www.gardena.com/int/support/robotic-mower-support-center/faq/); [Gardena AU FAQ](https://www.gardena.com/au/support/robotic-mower-support-center/faq-robotics/)
- Gardena Sileno minimo 250: A$999 at Bunnings Trade; ships with 150 m wire; Bluetooth app control, PIN code. — [Bunnings Trade minimo 250](https://trade.bunnings.com.au/gardena-sileno-minimo-250-robotic-lawnmower_p0346490); [PriceSpy spec list](https://pricespy.co.uk/product.php?p=5729576)
- Husqvarna secondary area: the boundary wire "must be laid out in a loop around the entire work area (A+B)"; "recommended maximum length of the boundary wire is 800 metres ... (for Aspire R4: 300 metres)"; "You will need to manually move the mower between them and select Secondary area"; "In secondary area mode, Automower operates for a selected period of time or until the battery is empty. It will not search for the charging station"; must reset to Main area before docking "otherwise it will not resume operation according to the schedule." — [Husqvarna AU KA-01689](https://www.husqvarna.com/au/support/articles/how-to-create-a-secondary-area-in-automower-boundary-wire-installations-ka-01689/)
- Husqvarna guide wire: "Automower Aspire R4 requires a guide wire for operation. It is not optional"; guide loop limit "150 m (490 ft) for Aspire R4"; guide wire handles passages "as narrow as 60 cm" and is strongly recommended for passages under 2 m; the R4 does not support profiles. — [Husqvarna AU KA-01429](https://www.husqvarna.com/au/support/how-to-lay-a-guide-wire-in-a-boundary-wire-automower-installation-ka-01429/)
- Aspire R4 connectivity: Bluetooth (30 m) and Wi-Fi; the cellular Automower Connect kit is "Not available for Automower models Aspire R4 and 105". — [Husqvarna AU KA-01272](https://www.husqvarna.com/au/support/connect-and-control-automower-with-the-automower-connect-app-ka-01272/)
- Bosch Indego S+ MultiArea requires a second base station and the owner carrying the mower between gardens. — [Bosch press release](https://www.bosch-presse.de/pressportal/de/en/more-comfort-thanks-to-multiarea-function-autonomous-lawn-care-of-multiple-garden-areas-with-the-indego-s-169412.html)

### Inferences
- A wire loop could in theory be run from the backyard, down a side passage and across a private concrete path to the front lawn (wire in paving joints), making front+back one loop, but the 15–60 cm corridor must be drivable grass-or-level surface the whole way and the mower cannot legally/physically be wired across a public footpath to the nature strip. For an unattended house this is a fail.
- Husqvarna R4 and Gardena minimo are explicitly carry-and-start designs for separated areas and will not return to dock from a secondary area, so they fail the "empty house" criterion outright.

### Gaps
- No Husqvarna AU price for Aspire R4 captured (product page returned 404).
- No source found on wire-mower installs that cross a driveway used by cars (wire durability, cutting into concrete).

## Key question 3: For RTK models, how do narrow side passages next to a house wall, trees or fences affect signal, and what workarounds exist?

### Takeaway
Narrow passages beside walls degrade RTK fix and trigger obstacle-avoidance refusals; all RTK brands in this class fuse camera/vision (and Mammotion's NetRTK removes the local antenna) so the mower can dead-reckon through a channel, and Navimow/Ecovacs publish specific workarounds (VisionFence-off zone, splitting zones, disabling channel obstacle avoidance).

### Cited Findings
- Navimow: the mower can skip narrow passages because obstacle detection treats close walls as obstacles and turns back; high walls and fences block signal; fixes are a "VisionFence-Off zone" over the passage, widening/reshaping the passage, or making it its own zone. — [Navimow: missing areas](https://navimow.com/blogs/navimow-academy/why-is-my-navimow-missing-some-areas); [Navimow: mowing same area](https://navimow.com/blogs/navimow-academy/why-does-my-navimow-keep-mowing-the-same-area); [Segway i1 support](https://segwaynavimow.zendesk.com/hc/en-us/articles/53577932012697--Navimow-i1-What-should-I-do-if-the-certain-area-is-uncut)
- Navimow error 6116 "Failed to pass through the channel" (i1): press STOP and resume; if recurring, create a VisionFence-off zone around the area and disable Channel Obstacle Avoidance; error 6111 path planning: a channel exit too close to an off-limit island should be deleted and recreated. — [Segway i1 error 6116](https://segwaynavimow.zendesk.com/hc/en-us/articles/53577949279897--Navimow-i1-My-Navimow-i1-is-displaying-error-code-6116-What-should-I-do)
- Navimow i105 marketing: "avoid obstacles without fear of weak signal within channels" (i.e., RTK + vision fusion in channels). — [navimow.segway.com i105](https://navimow.segway.com/collections/all/products/navimow-i105)
- Navimow signal weak article lists causes: large single zone, poor antenna/charging-station placement; third-party guide says the i-series antenna cable is ~10 m and recommends 15+ satellites for Fixed status (Navimow AU sells an antenna extension cable, A$69). — [Navimow: weak signal](https://navimow.com/blogs/navimow-academy/why-is-my-navimow-gps-rtk-or-positioning-signal-weak); [Trunetto (third party)](https://www.trunetto.com/troubleshooting/smart-lawn-garden/segway-navimow/segway-navimow-gps-signal-lost); [au.navimow.com](https://au.navimow.com/collections/all/products/navimow-i105a-robot-lawn-mower)
- Navimow Network RTK: "Where Network RTK coverage is available, there's no need to install a local antenna", included at no extra cost (check by postcode). — [Navimow Academy](https://navimow.com/blogs/navimow-academy/multi-zone-mowing)
- Mammotion Yuka mini: "Free NetRTK for Automatic, Centimeter-Level Positioning in Any Conditions", "No Wire, No RTK Installation", plus "AI Object Identification and Avoidance"; Notebookcheck found "reliable navigation, optionally without RTK antenna". — [au.mammotion.com](https://au.mammotion.com/products/yuka-mini-robot-lawn-mower); [Notebookcheck Yuka mini](https://www.notebookcheck.net/Excellent-robotic-robotic-lawnmower-for-small-gardens-Mammotion-Yuka-Mini-in-test.1076114.0.html)
- Ecovacs O600 RTK: "TrueMapping 2.0 RTK" with camera ("Multi-fusion RTK Navigation"); passes 70 cm gaps. — [The Good Guys O600 RTK](https://www.thegoodguys.com.au/ecovacs-goat-o600-rtk-robotic-lawn-mower-goat-o600-rtk); [Ecovacs UK O600 RTK](https://www.ecovacs.com/uk/goat-robotic-lawn-mower/goat-o600-rtk)
- Segway NZ case study: mower got "lost" under tree cover only while VisionFence was off and stopped once it was turned on. — [Segway NZ blog](https://www.segway.co.nz/blogs/blog/example-3-navimow-conquers-complex-kiwi-lawn-layouts)
- i105 user reviews: "GPS not accurate enough", camera "thinks dry patches are obstacles"; Yahoo review calls navigation "the biggest issue with the Navimow i105N". — [Yahoo/Tom's Guide i105N](https://tech.yahoo.com/home/articles/segway-navimow-i105n-review-cost-220012288.html)

### Inferences
- A 1 m+ wide side passage along a house wall is workable on Navimow/Ecovacs/Mammotion but should be drawn as a channel (not mowing area) and, on Navimow, given a VisionFence-off zone if error 6116 recurs. Expect some tuning visits in the first weeks — relevant because nobody lives on site.
- Mammotion's NetRTK and Navimow's Network RTK (where available by postcode) remove the local antenna and its 10 m cable constraint, which simplifies an install at a property with limited outdoor power.

### Gaps
- No quantitative data on RTK fix loss vs. passage width/wall height for any model.
- Network RTK coverage in Australia by postcode was not verified.

## Key question 4: For vision/camera-only models, do they need a visible grass path or can they define a path over hard surfaces?

### Takeaway
Eufy's vision-only E15/E18 (and C15) explicitly allow a drawn pathway across hard surfaces 1–60 m long; concrete/asphalt/paving are "the most straightforward surfaces", while gravel, bark and any kerb/step are problematic. Worx Vision cannot draw a path: it drives in a straight line between RFID tags no more than 6 m apart.

### Cited Findings
- Eufy/Anker: a pathway "can be 1–60 m long" and "should be flat and fully passable"; concrete, asphalt and paving are "usually the most straightforward surfaces"; for loose gravel lay "two flush rows of solid pavers"; bark/wood chips "rarely reliable crossing surfaces"; route should have "no raised kerbs or steps" and "no steps, gates or public access"; suggested width "80–100 cm"; "avoid scheduling crossings when cars are regularly entering or leaving the property"; the mower "must be able to find its charging station from every connected zone". (Article is written around the C15 but describes the shared pathway feature.) — [Anker/eufy UK: cross path](https://www.anker.com/uk/blogs/lawn-mower/robot-lawn-mower-cross-path)
- Eufy AU blog: "Mapping alone does not let a mower move through a solid barrier"; driveways and paths "should not automatically be treated as mower routes"; "Connected zones may share a charging station". — [eufy AU: multiple lawn areas](https://www.eufy.com/au/blogs/lawn-mower/robot-lawn-mower-multiple-lawn-areas)
- Eufy E15: slope 40% (18°), cutting width 203 mm, IPX6, objects "less than 5cm" high not recognised; third-party site lists 30 mm crossing height; connectivity "Wi-fi, Bluetooth & 4G (sim optional)". — [eufy E15 product](https://www.eufy.com/products/t28801a1); [TechRadar E15](https://www.techradar.com/home/small-appliances/eufy-e15-robot-lawn-mower-review); [SmartHomeCompared](https://smarthomecompared.com/robot-lawn-mowers/eufy-robot-lawn-mower-e15)
- Worx Vision RFID: path between zones "< 6 m", steps "< 3 cm", tags on flat ground 50–60 cm from the lawn edge, mower moves "in a straight line"; the page does not require grass between zones but does require a clear straight path. — [Worx wiki Vision RFID](https://wiki.worx.com/en/Landroid-Vision-Installation-Setup-and-Usage/Multi-Zone-Setup-with-RFID-tags-f35b)
- Worx guidance that separated lawns need "manual repositioning or a second charging station" (Classic page). — [Worx wiki Classic](https://wiki.worx.com/en/Landroid-Classic-Installation-Setup-and-Usage/Multi-Zone-Setup)

### Inferences
- Eufy E15 is the only vision-only unit that could do the user's 50 m route, but at A$2,999 RRP it is more than double the budget; a Worx Vision at A$1,699 is both over budget and limited to 6 m hops.

### Gaps
- Eufy's E15/E18-specific pathway article is a video only; no written E15 statement on kerbs or gates beyond the generic blog.

## Key question 5: Can any mower mow a nature strip across a footpath from the front yard, and what are the practical/legal/theft considerations in Australia?

### Takeaway
Technically the same channel/path feature can extend to the nature strip if the footpath crossing is flush (no kerb > ~3–4 cm) and within width limits; but every brand's guidance warns against routes with public access, the nature strip is council road reserve where mowing is a resident expectation rather than a right to operate machinery, and theft/tracking requires a paid 4G module on all brands in this class.

### Cited Findings
- Eufy pathway guidance: choose a route with "no steps, gates or public access". — [Anker/eufy UK: cross path](https://www.anker.com/uk/blogs/lawn-mower/robot-lawn-mower-cross-path)
- Eufy AU: "Many Australian properties have a nature strip, front lawn and backyard separated by a driveway, gate or paved path" (used as an argument for moving a conventional mower). — [eufy AU: robot vs electric](https://www.eufy.com/au/blogs/lawn-mower/robot-vs-electric-lawn-mower)
- Council position on nature strips varies: Boroondara (VIC) "residents are responsible for mowing the grass on the nature strip directly outside their property"; Willoughby (NSW) "does not engage in the regular maintenance of the nature strip/road verge outside private property, this includes mowing"; Narrabri notes the urban road reserve is vested in Council under the Roads Act; Geelong "encouraged to maintain". — [Boroondara](https://www.boroondara.vic.gov.au/parks-recreation/grass-maintenance); [Willoughby](https://www.willoughby.nsw.gov.au/Residents/Trees/Nature-strip-maintenance-and-planting); [Narrabri policy](https://www.narrabri.nsw.gov.au/files/assets/public/v/1/1.-your-council/policy-register/ecm_1331746_v8_maintenance-of-nature-strips-in-urban-areas-policy-adopted-18-october-2022-minute-no-336-2022.pdf); [Geelong](https://www.geelongcity.vic.gov.au/services/roads-streets-and-transport/nature-strips)
- Anti-theft, Navimow i105: "APP alerts and GPS tracking" when leaving the safety zone "requires separate purchase of Navimow Access+ 4G module" (A$199 in AU). — [au.navimow.com](https://au.navimow.com/collections/all/products/navimow-i105a-robot-lawn-mower)
- Anti-theft, Yuka mini: GPS real-time location, geofence alarm, first-activator ownership lock; 4G module A$229 with 3-year trial; Mammotion AU terms say YUKA mini in AU "doesn't include a built-in 4G module". — [au.mammotion.com](https://au.mammotion.com/products/yuka-mini-robot-lawn-mower); [Mammotion AU 4G terms](https://au.mammotion.com/pages/mammotion-4g-service-terms)
- Anti-theft, Dreame A1 Pro: Off-Map Alarm ("lock immediately and trigger an alarm"), Lift Alarm, live Google Maps tracking — all require the Link Module; PIN required. — [Dreame A1 Pro manual](https://www.manualslib.tech/guide/1005914/dreame-a1-pro-manual.html)
- Anti-theft, Worx Vision: "Find My Landroid" 4G module A$349 at Bunnings with GPS tracking and remote lock. — [Bunnings WA0934](https://www.bunnings.com.au/worx-landroid-vision-cloud-find-my-landroid-anti-theft-module-with-4g-wa0934_p1195896)
- Anti-theft, Ecovacs O600 RTK: Good Guys page lists lift/collision/rain sensors; GPS theft tracking not shown in captured text. — [The Good Guys O600 RTK](https://www.thegoodguys.com.au/ecovacs-goat-o600-rtk-robotic-lawn-mower-goat-o600-rtk)
- Husqvarna: stolen Automower GPS position registers every 30 s (Connect models only; R4 cannot take the Connect kit). — [Husqvarna AU KA-01075](https://cms.husqvarna.com/au/support/digital-solutions-self-service/how-often-do-i-get-gps-information-in-theft-tracking-ka-01075); [KA-01272](https://www.husqvarna.com/au/support/connect-and-control-automower-with-the-automower-connect-app-ka-01272/)
- Eufy: GPS tracking "does not physically prevent theft"; theft is "most often opportunistic ... mowers left in open, visible, or easy-to-access gardens". — [eufy AU theft protection](https://www.eufy.com/au/blogs/lawn-mower/robot-lawn-mower-theft-protection); [Anker UK](https://www.anker.com/uk/blogs/lawn-mower/do-robot-lawn-mowers-get-stolen)

### Inferences
- A mower that mows the nature strip at an unoccupied house is an obvious opportunistic theft target and a liability exposure (pedestrians, prams, dogs on a public footpath). Budget for the brand's 4G/GPS module (A$199–349) and a PIN/geofence if the nature strip is in scope; or exclude the nature strip and keep the mower behind the front fence.
- No council policy found prohibits a robot mower on a nature strip, but none authorises unattended machinery on public land either; obstructing a footpath is the practical risk.

### Gaps
- No Australian council policy or case specifically addressing robot mowers on nature strips; no AU theft statistics for robot mowers.
- Ecovacs GOAT O600 RTK GPS/anti-theft specifics not confirmed from captured pages.

## Key question 6: If autonomous travel isn't possible, which models make manual carry-over workable?

### Takeaway
Irrelevant to the user's revised (empty-house) requirement, but for completeness: Husqvarna R4 and Gardena minimo have "secondary area"/independent-loop modes that run until the battery dies with no auto-dock; Bosch Indego S+ MultiArea needs a second dock; Eufy E15 Gen2 (2 maps) is the only vision mower with multiple saved maps, and none of these satisfy unattended operation.

### Cited Findings
- Husqvarna secondary area mode: runs "for a selected period of time or until the battery is empty. It will not search for the charging station"; must be manually docked. — [Husqvarna AU KA-01689](https://www.husqvarna.com/au/support/articles/how-to-create-a-secondary-area-in-automower-boundary-wire-installations-ka-01689/)
- Gardena: separate area via "independent boundary wire". — [Gardena INT FAQ](https://www.gardena.com/int/support/robotic-mower-support-center/faq/)
- Bosch MultiArea: second base station, owner carries mower. — [Bosch press](https://www.bosch-presse.de/pressportal/de/en/more-comfort-thanks-to-multiarea-function-autonomous-lawn-care-of-multiple-garden-areas-with-the-indego-s-169412.html)
- Eufy: E15/E18 one map per base station; E15 Gen2 "up to 2 main maps and 1 additional spot-mowing map". — [eufy support](https://service.eufy.com/article-description/How-many-maps-can-the-E15-E18-and-E15Gen2-Robot-Lawn-Mowers-support-Are-they-capable-of-working-on-multiple-lawns)
- Worx wire Landroid: separated zones -> "manual repositioning or a second charging station". — [Worx wiki Classic](https://wiki.worx.com/en/Landroid-Classic-Installation-Setup-and-Usage/Multi-Zone-Setup)

### Inferences
- All manual-carry designs fail the user's criterion; they are listed only so the report can explain why wire mowers (often the cheapest at Bunnings) are excluded.

### Gaps
- None material.

## Key question 7: Step/kerb height and slope limits for each model

### Takeaway
Published obstacle/step clearances are small (3–4 cm) across the class, so a standard Australian kerb (typically 10–15 cm) or a raised footpath edge is a hard stop; a flush driveway crossover or ramp is required. Slope capability is ample for a suburban block (24–50% quoted).

### Cited Findings
- Navimow i105: slope "up to 30% (17°)", 10% at the boundary; passages must be >= 40 cm high and 100 cm wide; mower reverses from hard obstacles "taller than 10 cm" (no step-crossing height published). — [navimow.segway.com i105](https://navimow.segway.com/collections/all/products/navimow-i105); [au.navimow.com](https://au.navimow.com/collections/all/products/navimow-i105a-robot-lawn-mower); [i-series manual p.30](https://manualslib.fr/manual/824766/Segway-Navimow-I-Serie.html?page=30)
- Ecovacs GOAT O600 RTK: slope up to 45% (Good Guys) / 24° (JB Hi-Fi); "3 cm barrier crossing" on Ecovacs AU O600 page; O800 manual: if lawn-edge height difference > 3 cm keep 10 cm from edge. — [The Good Guys O600 RTK](https://www.thegoodguys.com.au/ecovacs-goat-o600-rtk-robotic-lawn-mower-goat-o600-rtk); [Ecovacs AU O600 RTK](https://www.ecovacs.com/au/shop/goat-robotic-lawn-mower/goat-o600-rtk); [O800 manual p.23](https://www.manualslib.fr/manual/937901/Ecovacs-Goat-O800-Rtk.html?page=23)
- Mammotion Yuka mini: slopes "up to 50% (27°)"; obstacle detection down to 2.5 cm; no step-crossing height published. — [au.mammotion.com](https://au.mammotion.com/products/yuka-mini-robot-lawn-mower); [mammotion.com Yuka mini](https://mammotion.com/pages/yuka-mini)
- Eufy E15: slope 40% (18°); third-party crossing height 30 mm; eufy: route must have "no raised kerbs or steps". — [eufy E15](https://www.eufy.com/products/t28801a1); [SmartHomeCompared](https://smarthomecompared.com/robot-lawn-mowers/eufy-robot-lawn-mower-e15); [Anker/eufy cross path](https://www.anker.com/uk/blogs/lawn-mower/robot-lawn-mower-cross-path)
- Dreame A1 Pro: "cannot cross obstacles higher than 4 cm"; mapping slopes <= 27% (15°), mowing up to 45% (24°). — [Dreame A1 Pro manual](https://www.manualslib.tech/guide/1005914/dreame-a1-pro-manual.html)
- Worx Landroid Vision: steps on inter-zone path "< 3 cm". — [Worx wiki Vision](https://wiki.worx.com/en/Landroid-Vision-Installation-Setup-and-Usage/Multi-Zone-Setup-with-RFID-tags-f35b)
- Gardena Sileno minimo: slope 25%; Sileno city 35%; Worx wire: walkway "level with the lawn", ramp if not. — [Gardena INT FAQ](https://www.gardena.com/int/support/robotic-mower-support-center/faq/); [Worx wiki Classic](https://wiki.worx.com/en/Landroid-Classic-Installation-Setup-and-Usage/Multi-Zone-Setup)

### Inferences
- The decisive physical question for the nature strip is the footpath-to-verge and footpath-to-front-lawn edges: unless both are flush within ~3 cm, a small timber/rubber ramp is needed, and a ramp on a public footpath is itself a trip hazard.

### Gaps
- Navimow, Mammotion and Husqvarna do not publish a step-crossing height.

## Additional question (coordinator): connectivity along the route, dock power, and closed-gate behaviour

### Takeaway
All candidate mowers set up over Bluetooth and report via home Wi-Fi; for a house with nobody home, remote monitoring/control requires either Wi-Fi that reaches the dock or the brand's optional 4G module (Navimow A$199, Mammotion A$229, Worx A$349, Eufy SIM optional; Husqvarna R4 cannot take one). Every dock needs a mains power supply (IPX6 docks, low-voltage cable typically 5–10 m from an outlet). A closed gate is treated as an obstacle: the mower stalls with a channel/path error and will not reach the far zones, and may not return to dock until it is reopened.

### Cited Findings
- Navimow i105 AU: "Wi-Fi and Bluetooth support real-time status and app control"; app supports Bluetooth, Wi-Fi and 4G; Access+ 4G module A$199 sold separately. — [au.navimow.com](https://au.navimow.com/collections/all/products/navimow-i105a-robot-lawn-mower)
- Navimow error 6107 "cannot find the charging station" fix is to press STOP and place the mower on the dock manually; error 6116 "Failed to pass through the channel" fix is STOP/resume or redraw; a Reddit user asked whether the mower would route around a channel blocked by a closed gate (no official answer captured). — [Segway error 6107 (MowGate)](https://segwaynavimow.zendesk.com/hc/en-us/articles/55727577924633--Navimow-MowGate-What-should-I-do-if-Error-Code-6107-occurs-while-using-MowGate); [Segway i1 6116](https://segwaynavimow.zendesk.com/hc/en-us/articles/53577949279897--Navimow-i1-My-Navimow-i1-is-displaying-error-code-6116-What-should-I-do); [r/SegwayNavimow mirror](https://redlib.hbubli.cc/r/SegwayNavimow)
- Navimow sells a "MowGate" magnet-unlocked gate accessory whose passage relies on reflective markers and a clean camera; failures occur with dirty markers, poor light, or animals near the gate. — [Segway MowGate support](https://segwaynavimow.zendesk.com/hc/en-us/articles/55727506261657--Navimow-MowGate-What-should-I-do-if-the-mower-cannot-pass-through-MowGate)
- Mammotion 4G: lets you "start, pause, or adjust mowing operations at any time, whether you are at home or away"; in AU the module is separate (A$229, 3-year trial); basic functions also via Wi-Fi/Bluetooth; AU users "are not supported to change and use their own SIM cards". — [Mammotion 4G guide](https://uk.mammotion.com/blogs/news/mammotion-4g-service-guide); [Mammotion AU terms](https://au.mammotion.com/pages/mammotion-4g-service-terms); [au.mammotion.com](https://au.mammotion.com/products/yuka-mini-robot-lawn-mower)
- Eufy E15: "Wi-fi, Bluetooth & 4G (sim optional)"; eufy NZ: 4G data can be subscribed via the app if Wi-Fi doesn't cover the garden; keep the charging cable 30 cm above ground to prevent water damage. — [TechRadar E15](https://www.techradar.com/home/small-appliances/eufy-e15-robot-lawn-mower-review); [eufy NZ E15](https://www.eufy.com/nz/products/eufy-e15-robot-lawn-mower)
- Ecovacs O600 RTK: Good Guys lists "Bluetooth and the ECOVACS HOME App for remote control and scheduling" and an "IPX6-rated station"; mapping requires following within 6 m for Bluetooth; Ecovacs AU sells a 10 m RTK extension cable (A$49.99). — [The Good Guys O600 RTK](https://www.thegoodguys.com.au/ecovacs-goat-o600-rtk-robotic-lawn-mower-goat-o600-rtk); [O800 manual p.23](https://www.manualslib.fr/manual/937901/Ecovacs-Goat-O800-Rtk.html?page=23); [Ecovacs AU O600](https://www.ecovacs.com/au/shop/goat-robotic-lawn-mower/goat-o600-rtk)
- Worx Vision: "Find My Landroid" 4G anti-theft module A$349 (WR305EA/308EA/318EA). — [Bunnings WA0934](https://www.bunnings.com.au/worx-landroid-vision-cloud-find-my-landroid-anti-theft-module-with-4g-wa0934_p1195896)
- Husqvarna Aspire R4: Bluetooth (30 m) + Wi-Fi only; Connect cellular kit "Not available for ... Aspire R4". — [Husqvarna AU KA-01272](https://www.husqvarna.com/au/support/connect-and-control-automower-with-the-automower-connect-app-ka-01272/)
- Dock placement/power: Dreame requires level ground "close to a power outlet" with 1 m clearance; Navimow i-series antenna cable ~10 m (third party) and AU sells an antenna extension; Mammotion ships a 5 m RTK extension and "Charging Station Power Supply"; Yuka mini/Ecovacs docks are IPX6. — [Dreame A1 Pro manual](https://www.manualslib.tech/guide/1005914/dreame-a1-pro-manual.html); [Trunetto](https://www.trunetto.com/troubleshooting/smart-lawn-garden/segway-navimow/segway-navimow-gps-signal-lost); [au.mammotion.com](https://au.mammotion.com/products/yuka-mini-robot-lawn-mower)
- Eufy: a mower "must be able to find its charging station from every connected zone" and pathway routes should avoid gates. — [Anker/eufy cross path](https://www.anker.com/uk/blogs/lawn-mower/robot-lawn-mower-cross-path)

### Inferences
- For an unoccupied house, the owner should budget for (a) a weatherproof outdoor GPO or a cable run from inside for the dock, (b) either a Wi-Fi router left on with coverage to the dock or the brand's 4G module (Navimow i105 + Access+ ≈ A$1,998; Yuka mini 600 + 4G ≈ A$1,728; GOAT O600 RTK ≈ A$1,087–1,299 with Bluetooth/Wi-Fi only — 4G availability for the O600 was not confirmed), and (c) leaving any side gate permanently open or fitting a mower-sized cut-out/gap >= 1 m wide (Navimow) / 1.2 m (Ecovacs) / 1.5 m (Dreame).
- Because a stalled mower cannot be rescued on site, the brands with remote live view/4G (Navimow Access+, Mammotion 4G with FPV, Eufy 4G) are materially better for this scenario than Bluetooth-only control.

### Gaps
- Dock power cable lengths were not found for Navimow i105, Ecovacs O600 RTK or Yuka mini.
- No official statement from any brand on what the mower does when a previously mapped channel is blocked by a closed gate; only error-code pages and one unanswered forum question were found.
- Ecovacs O600 RTK Wi-Fi/4G specifics not captured from AU retailer pages.
