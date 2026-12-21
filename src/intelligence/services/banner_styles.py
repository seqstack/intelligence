"""Banner styles: historical and modern visual movements a topic banner can be drawn in.

Each style is a visual grammar, not a pastiche: palette, shapes, composition and
texture. Styles with renderer "svg" are drawn by Claude as SVG. Painterly and
photographic styles have renderer "image": Claude turns the brief and the topic
into a prompt for a local raster image model (see ``image_render``), and they
stay disabled when no such model is installed.

Named artists are historical (died long ago); no living artist is imitated.
STYLES is in time order, oldest first.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

# The style picker's samples (an owl in every style), made by `python -m intelligence banner-swatches`.
SWATCH_DIR = Path(__file__).resolve().parent.parent / "static" / "swatches"


@dataclass(frozen=True)
class Style:
    key: str
    name: str
    era: str
    brief: str           # the visual grammar handed to the model
    renderer: str = "svg"  # svg (Claude draws it) | image (Claude writes a prompt; an image model paints it)

    def public(self) -> dict[str, Any]:
        d = asdict(self)
        d["available"] = self.renderer == "svg" or image_renderer() is not None
        d["about"] = ABOUT.get(self.key, "")
        d["period"], d["period_span"] = period(self.key)
        d["swatch"] = swatch_url(self.key)
        return d


STYLES: tuple[Style, ...] = (
    Style("cave-painting", "Cave painting", "Palaeolithic, c. 40,000–12,000 years ago",
          "Animals drawn in red and yellow ochre, charcoal black and white clay on uneven limestone: bison, horses, "
          "deer and aurochs in confident outline with soft blown-pigment shading, overlapping as if painted over "
          "centuries. Negative hand stencils, rows of dots and signs. The rock is part of the picture: bulges, "
          "cracks and mineral stains, lit warmly as if by a flickering lamp. No modern objects.", renderer="image"),
    Style("egyptian", "Egyptian tomb painting", "Egypt, c. 2600–1000 BCE",
          "Flat colour in strict horizontal registers separated by thin bands. Palette: Egyptian blue (#1f5fa8), "
          "malachite green, red ochre, yellow ochre, black and white on a pale limestone ground (#efe2c4). "
          "Figures and animals in composite profile, all the same height in a row; papyrus and lotus borders, "
          "reed boats, stylised water as zigzag lines, stars on a blue ceiling band. No hieroglyphs: they are "
          "writing."),
    Style("greek-black-figure", "Greek black-figure pottery", "Greece, c. 700–480 BCE",
          "Glossy black silhouettes on terracotta orange (#c8693a) with details scratched through as thin "
          "orange lines; touches of added purple-red and white. A frieze band of figures or animals between "
          "meander (Greek key) and tongue-pattern borders, palmettes and rays at the edges. Graceful, taut "
          "outlines; the curve of a vase surface suggested by a subtle radial gradient."),
    Style("nazca", "Nazca geoglyphs", "Peru, c. 500 BCE–500 CE",
          "The desert seen from high above: a reddish-brown stony plain (#9c5b3a with feTurbulence grain) on "
          "which pale lines are scraped. One giant figure drawn as a single continuous line that never crosses "
          "itself (hummingbird, monkey with spiral tail, spider, whale), plus long dead-straight lines, "
          "trapezoids and spirals running off the edges. Pale line colour #e8d2b0, even width, rounded ends."),
    Style("celtic-la-tene", "Celtic La Tène", "Europe, c. 450–1 BCE",
          "Flowing Iron Age ornament: triskeles, trumpet spirals, S-curves and lobed leaf shapes that swell and "
          "taper, arranged in loose asymmetric balance. Bronze and gold (#b08d57, #d9b26a) relief on dark "
          "patinated green or deep red enamel; small round studs. Compass-drawn curves, no straight lines."),
    Style("roman-mosaic", "Roman mosaic", "Roman Empire, c. 100 BCE–400 CE",
          "Built from tesserae: small square tiles (about 10–14 px) with thin grout gaps, laid in rows that "
          "follow the contours of each shape (opus vermiculatum). Muted stone palette: terracotta, ochre, slate, "
          "cream, black, a little glass blue-green. A guilloche (braided) border, a central emblema with "
          "fish, birds, vines or geometric rosettes. Use <pattern> for the background tile field."),
    Style("illuminated", "Illuminated manuscript", "Medieval Europe, 7th–15th c.",
          "Rich borders of interlaced knotwork and vines, gold leaf highlights, deep vermilion, lapis blue and "
          "verdigris green on vellum (#f1e6c8). A decorative initial-like geometric block (no letters), small "
          "stylised birds or leaves, dotted outlines."),
    Style("islamic-geometric", "Islamic geometric pattern", "8th c.–present",
          "Interlaced star-and-polygon tessellation (8-, 10- or 12-fold stars) built from a repeated unit cell "
          "(use <pattern> or <use>). Interlacing bands over/under, lapis blue, turquoise, white, gold accents. "
          "Perfect symmetry, infinite repeat to the edges."),
    Style("ink-wash", "East Asian ink wash", "China and Japan, 8th c.–present",
          "Sumi ink on white rice paper, from pale grey washes to dense black. Expressive brushstrokes, ink "
          "bleeding softly into damp paper, mountains dissolving into mist, bamboo, pine or rocks with few "
          "strokes, large areas of empty paper. A small red seal-like square is the only colour (no characters).",
          renderer="image"),
    Style("urnes", "Viking Urnes style", "Scandinavia, c. 1050–1150",
          "Slender, ribbon-like beasts and snakes with almond eyes, interlaced in loose figure-of-eight loops "
          "that cross at open angles; thick and thin lines alternate as each body tapers. Carved-wood look: warm "
          "oak (#8a5a33) relief with darker grooves, or silver lines on black. Asymmetric, rhythmic, elegant."),
    Style("stained-glass", "Gothic stained glass", "Europe, c. 1140–1400",
          "Jewel-coloured glass panes (ruby #9b1b30, cobalt #1d3f8f, emerald, amber, violet) held in thick black "
          "lead lines (stroke 6–10 px, rounded joins) inside a pointed-arch or rose-window armature of stone grey. "
          "Each pane slightly mottled (feTurbulence) and glowing, as if lit from behind. Medallions with "
          "symbolic motifs, foliage and geometric fillers."),
    Style("aztec-codex", "Aztec and Mixtec codex", "Mexico, c. 1200–1521",
          "A painted screenfold page: thick even black outlines, flat bright colour (red #b8322a, turquoise "
          "#2f9c95, yellow ochre, maize yellow, black) on white lime-coated ground. Stylised animals, flowers, "
          "water streams with shell-like curls, mountains as bell shapes, footprint trails showing journeys, "
          "speech-scroll volutes, square day-sign frames. Arranged on red guide lines in a meandering path. "
          "No deities, sacrifice or warfare."),
    Style("ming-porcelain", "Ming blue-and-white porcelain", "China, 14th–17th c.",
          "Cobalt blue (#1e3f8c, with darker #12275a pooling) painted on glossy white porcelain (#f6f7f2). "
          "Lotus scrolls, peonies, waves, clouds, rocks and pine; concentric border bands of key fret, petal "
          "panels and wave crests. Brush-drawn outline then wash fill, slight heaping where the blue is thicker."),
    Style("russian-icon", "Russian icon painting (after Rublev)", "Russia, 14th–16th c.",
          "Egg tempera on a gesso panel with a burnished gold ground. Stylised rocky hills built from stepped "
          "ledges, slender architecture drawn in reverse perspective, a strip of green ground, flowing drapery-"
          "like folds in cinnabar, ochre and soft blue-green. Gentle highlights in fine parallel lines, a worn "
          "craquelure surface. Landscape, architecture and symbolic objects only: no saints or holy figures.",
          renderer="image"),
    Style("ebru", "Ebru marbling", "Ottoman Empire, 15th c.–present",
          "Turkish paper marbling: drops of pigment floated on thickened water, then combed and dragged into "
          "feathered chevrons, nested curls and flower shapes (tulips, carnations) made of the same flowing "
          "colour. Indigo, ox-blood red, ochre and cream; crisp hairline boundaries between colours.",
          renderer="image"),
    Style("leonardo", "Notebook studies (after Leonardo)", "Italy, c. 1480–1519",
          "A page from a Renaissance notebook: brown iron-gall ink and red chalk on aged, foxed paper. Studies "
          "of mechanisms, water vortices, plants and geometric solids, drawn in curved hatching that follows "
          "the form, with construction lines and several studies overlapping on the page. No handwriting or "
          "text anywhere.", renderer="image"),
    Style("woodcut", "Northern Renaissance woodcut (after Dürer)", "Germany, c. 1500",
          "Black ink on cream paper only. Forms modelled entirely with parallel and cross-hatched lines that "
          "follow contours; dense hatching for shadow, bare paper for light. Swirling clouds, rays, rocky "
          "landscape or symbolic objects. Bold outline, high detail."),
    Style("persian-miniature", "Persian miniature", "Iran, 14th–17th c.",
          "A jewel-like garden scene with several viewpoints at once: flat bright colour (lapis, vermilion, "
          "malachite, saffron) with fine dark outlines, a gold or deep-blue sky, a rising pink-lavender "
          "hillside of spongy rocks, flowering trees, cypresses, a stream in silver, tiled pavilions with "
          "patterned surfaces. A decorated border band. Tiny, precise detail everywhere."),
    Style("ukiyo-e", "Ukiyo-e woodblock", "Japan, 17th–19th c.",
          "Flat areas of colour with crisp outlines, as in an Edo-period woodblock print. Palette: Prussian blue, "
          "indigo, pale ochre paper ground (#efe3c8), muted vermilion, a little sumi black. Stylised waves with "
          "claw-like curling crests, layered bands of hills or clouds, a bokashi gradient sky (one linearGradient "
          "fading to paper). Strong diagonal composition and negative space. Fine parallel lines for water."),
    Style("kuba-textile", "Kuba textile", "Congo, 17th c.–present",
          "Raffia cloth geometry in natural fibre tan (#c9a66b) with dark brown, black and rust: interlocking "
          "zigzags, lozenges, maze-like meanders and stepped bands that deliberately break, shift and change "
          "scale part-way across the field, so no two areas repeat exactly. Embroidered and cut-pile texture "
          "(small velvety tufts, slightly irregular edges)."),
    Style("rinpa", "Rinpa school", "Japan, 17th–18th c.",
          "A folding-screen composition on gold leaf (#d6b24a with faint square leaf seams): bold, simplified "
          "irises, plum branches, waves or grasses in mineral green and ultramarine, silver water that has "
          "darkened, and pooled ink (tarashikomi) blooms. Large decorative masses, cropped at the edges, much "
          "empty gold."),
    Style("rembrandt", "Chiaroscuro (after Rembrandt)", "Netherlands, 1630s–1660s",
          "Oil painting in deep warm browns and blacks with a single golden light source falling from the "
          "side. Subjects emerge from shadow; thick impasto on the highlights, glazed translucent darks, a "
          "restrained palette of umber, ochre, lead white and muted red. Still-life arrangement of objects "
          "that symbolise the topic, no faces.", renderer="image"),
    Style("papel-picado", "Papel picado", "Mexico, 19th c.–present",
          "A string of cut tissue-paper flags hung across the banner, each rectangle in a different bright "
          "colour (magenta, orange, turquoise, lime, yellow, violet), cut through with lace-like openings: "
          "flowers, birds, suns, scallops and a deckle-cut lower edge. Background visible through the cuts. "
          "Use mask or evenodd fill-rule for the cut-outs; flags sway slightly."),
    Style("turner", "Romantic atmosphere (after Turner)", "Britain, 1830s–40s",
          "Luminous oil-and-watercolour vortices of light, mist, storm and sea; forms dissolve into glowing "
          "yellow, white and pale blue haze, with dark accents swept into the swirl. Loose, energetic scumbled "
          "brushwork.", renderer="image"),
    Style("cyanotype", "Cyanotype", "1842–present",
          "A sun print in Prussian blue: white silhouettes of objects laid on the paper (botanical specimens, "
          "ferns, seaweed, lace or symbolic objects), with soft edges where light crept under. Uneven brushed "
          "edges of the coating, watercolour-paper texture.", renderer="image"),
    Style("blueprint", "Technical blueprint", "1840s–1950s",
          "Engineering drawing: white and pale cyan fine lines on Prussian blue (#123a6b) with a faint grid. "
          "Orthographic projections, dimension arrows, construction circles, section hatching and exploded "
          "diagrams of an abstract mechanism that relates to the topic. No labels or numbers."),
    Style("topographic", "Topographic contour map", "19th c.–present",
          "Nested, smooth contour lines like an elevation map, with every fifth line heavier. Hypsometric tints "
          "from green through ochre to white, or monochrome lines on paper. A few rivers as blue curves. Organic "
          "flowing terrain that suggests the topic's landscape."),
    Style("ledger-art", "Plains ledger art", "Great Plains, 1860s–1930s",
          "Drawing on a page of a 19th-century account book: faint ruled blue lines and a red margin line on "
          "aged paper (#ede3cc). Horses and animals in crisp profile with flat colour from pencil and crayon "
          "(red, blue, green, yellow, brown), simple ground lines, hoofprint trails, stars and clouds. Narrative "
          "left-to-right movement. No sacred regalia, headdresses or ceremonial objects."),
    Style("arts-and-crafts", "Arts and Crafts wallpaper (after Morris)", "Britain, 1860s–1890s",
          "A dense repeating botanical pattern: willow boughs, acanthus leaves, honeysuckle and small birds woven "
          "through scrolling stems, filling the field with no empty space. Flat colours in indigo, madder red, "
          "weld yellow, olive and cream, with a darker outline; a clear half-drop repeat (use <pattern>)."),
    Style("impressionism", "Impressionism", "France, 1870s–1880s",
          "Oil paint in short, thick, separate brushstrokes of unmixed colour laid side by side, every stroke "
          "visible across the whole canvas and nothing blended smooth. Forms dissolve into dabs: water broken into "
          "horizontal flicks of blue, lilac and gold, foliage into flecks of green and yellow, sky into loose "
          "strokes. Coloured shadows in violet and blue, bright outdoor light, soft edges, no crisp lines or "
          "precise architecture. Painted quickly outdoors, the texture of the brush everywhere.",
          renderer="image"),
    Style("pointillism", "Pointillism (after Seurat)", "France, 1880s",
          "Every part of the picture, objects included, built from small, distinct round dots of pure, unmixed "
          "colour on a pale ground: no smooth areas, no outlines and no blended shading anywhere. Complementary "
          "colours sit dot beside dot (orange with blue, yellow with violet, red with green) so they mix in the "
          "eye; darker areas have denser, darker dots. A calm, ordered composition with simplified, stiff forms "
          "and still, luminous light.", renderer="image"),
    Style("van-gogh", "Post-Impressionism (after Van Gogh)", "France, 1886–1890",
          "Thick impasto oil in rhythmic, directional strokes that swirl through the sky and ripple across the "
          "land; cobalt and ultramarine against chrome yellow and orange, cypress-like flame shapes, glowing "
          "orbs of light with concentric halos. Every surface alive with visible brushwork.", renderer="image"),
    Style("art-nouveau", "Art Nouveau", "Europe, 1890–1910",
          "Whiplash curves and long organic lines that flow across the frame; stylised stems, tendrils, lilies, "
          "peacock-feather eyes. Ornamental border arcs. Palette: sage, olive, mustard, dusty rose, cream, with "
          "dark brown outlines of even weight. Symmetry broken by one sweeping curve."),
    Style("vienna-secession", "Vienna Secession", "Austria, 1897–1918",
          "Gilded mosaic surfaces: fields of small squares, spirals, eyes and rectangles in gold (#c9a227, #e3c565) "
          "against black and deep green. Strict rectangular panels framing ornate patterned areas; tall vertical "
          "rhythm. Decorative rather than illustrative."),
    Style("haeckel", "Scientific plates (after Haeckel)", "Germany, 1899–1904",
          "A detailed lithographic natural-history plate: radially symmetrical organisms (radiolarians, "
          "jellyfish, diatoms, siphonophores) arranged symmetrically on a plain cream or black ground, finely "
          "shaded, delicate muted colours. Scientific precision with ornamental beauty.", renderer="image"),
    Style("futurism", "Futurism", "Italy, 1909–1916",
          "Speed and dynamism: a form repeated in overlapping, shifted copies to show motion; force lines and "
          "sharp wedges radiating from the moving subject; fractured planes of a modern city or machine. "
          "Palette: hot red, orange, electric blue, black and white, with opacity for overlaps."),
    Style("kandinsky", "Lyrical abstraction (after Kandinsky)", "1910s–1920s",
          "A composition like a visual symphony: concentric circles, checkerboards, sharp triangles, crossing "
          "thin lines, arcs and dots in vivid, spiritual colour on a warm or dark ground. Elements interact "
          "rhythmically, some overlapping with transparency (opacity)."),
    Style("suprematism", "Suprematism", "1915–1920s",
          "Pure geometric forms floating in white space: rectangles, crosses, circles and thin bars at varied "
          "angles, as if drifting. Black, red, ochre, blue, few elements, generous emptiness. No horizon, no "
          "perspective."),
    Style("constructivism", "Russian Constructivism", "1915–1930s",
          "Dynamic diagonals, bold red and black on cream, wedges, circles, arcs and thick bars thrusting across "
          "the frame. Photomontage-like silhouettes replaced by abstract mechanical forms: gears, radio-mast "
          "lattices, beams. Strong tension and movement."),
    Style("de-stijl", "De Stijl", "Netherlands, 1917–31",
          "Neo-plastic grid: thick black horizontal and vertical bars dividing the plane into rectangles, a few "
          "filled with pure red, yellow or blue, the rest white. Strictly orthogonal, no curves, no diagonals. "
          "Unequal rectangles, asymmetric balance."),
    Style("dazzle", "Dazzle camouflage", "Britain and USA, 1917–1919",
          "Clashing high-contrast stripes, wedges and curves in black, white, grey, navy and sea-green that cut "
          "across each other at conflicting angles, breaking up a silhouette (a ship-like hull or the topic's "
          "main object) against a flat sea and sky. Bold, disorienting, hard-edged."),
    Style("bauhaus", "Bauhaus", "Germany, 1919–33",
          "Primary geometry: circles, squares, triangles, quarter-circles and bold bars on an off-white ground "
          "(#f2efe6). Palette: red #d0312d, yellow #f2c12e, blue #1f4e9c, black. Asymmetric balance on an "
          "implied grid; overlapping shapes create new colours through placement, not blending. No texture."),
    Style("art-deco", "Art Deco", "1920s–30s",
          "Sunbursts, stepped ziggurat forms, chevrons and fan motifs with strict bilateral symmetry. Thin parallel "
          "gold lines (#d4af37) on deep navy or black, accents of jade and cream. Geometric streamlining, "
          "concentric arcs, speed lines."),
    Style("wpa-poster", "WPA poster", "USA, 1935–1943",
          "A silkscreen poster: 4–6 flat, slightly chalky colours layered from far to near (dusty teal, sage, "
          "burnt orange, cream, deep brown), simplified landscape or object forms with clean edges, sun rays, "
          "strong silhouettes and a calm, heroic composition. Subtle paper grain."),
    Style("cut-outs", "Paper cut-outs (after Matisse)", "1940s–50s",
          "Large flat organic shapes as if cut from painted paper with scissors: seaweed fronds, leaves, stars, "
          "blobs, with slightly irregular edges. Saturated ultramarine, coral, lemon, emerald, black on white or "
          "on a single bold colour. Joyful, airy arrangement."),
    Style("drip-painting", "Abstract Expressionism drip (after Pollock)", "USA, 1947–1956",
          "An all-over field of poured and flung enamel paint on raw canvas: tangled skeins and splatters of "
          "black, white, aluminium silver, ochre and a little red, layered densely edge to edge with no focal "
          "point, wet pooled drops and thin whiplash trails.", renderer="image"),
    Style("mid-century", "Mid-century modern illustration", "1950s",
          "Atomic-age graphics: boomerangs, starbursts, kidney shapes, thin-legged geometric figures and "
          "simplified stylised landscapes. Palette: mustard, teal, burnt orange, olive, cream, charcoal. "
          "Slight misregistration between colour layers (offset shapes)."),
    Style("swiss", "International Typographic Style", "Switzerland, 1950s–60s",
          "Objective grid-based graphic design without text: a strict modular grid, flush alignments, circles and "
          "rectangles in precise mathematical progressions, one strong accent colour (red) with black and white. "
          "Rhythm through repetition and scale steps."),
    Style("polish-poster", "Polish poster school", "Poland, 1950s–70s",
          "A hand-painted surreal poster image: one strange, witty visual metaphor for the topic (objects merged "
          "or transformed), loose gouache and watercolour brushwork, collage fragments, bold flat background "
          "colour, dreamlike and slightly unsettling, generous empty space. No lettering.", renderer="image"),
    Style("hard-edge", "Hard-edge colour field", "USA, 1960s",
          "A few large areas of flat, saturated colour meeting at razor-sharp edges: bands, arcs, chevrons or "
          "interlocking curved shapes at monumental scale. 3–5 colours chosen for strong contrast (cadmium red "
          "against green, orange against blue), no texture, no outlines, no gradients."),
    Style("op-art", "Op Art (after Vasarely)", "1960s",
          "Optical illusion: grids of squares and circles that swell, twist or bulge through progressive "
          "distortion of size and spacing; moiré stripes; high-contrast black and white or vibrant complementary "
          "colours. Build it with many repeated shapes computed along a curve."),
    Style("pop-art", "Pop Art Ben-Day", "1960s",
          "Comic-print look: Ben-Day dot fields (pattern of circles), thick black outlines, flat primary colours "
          "(red, yellow, cyan) and stark white. Bold simplified object or abstract burst, speech-balloon-like "
          "shapes without text, halftone dot gradients."),
    Style("psychedelic", "Psychedelic concert poster", "San Francisco, 1966–1968",
          "Melting, swirling organic forms that fill every bit of the frame, Art Nouveau curves stretched and "
          "warped, concentric ripples and radiating rays. Vibrating complementary pairs of equal brightness "
          "(hot pink on green, orange on electric blue, purple on yellow). No lettering."),
    Style("supergraphics", "Seventies supergraphics", "1967–1979",
          "Giant parallel stripes in rounded bands that sweep, turn corners and arc like a rainbow across the "
          "whole banner, in brown, burnt orange, mustard, cream and avocado (or red, orange, yellow on white). "
          "Thick even stripes, smooth radii, flat colour, bold and warm."),
    Style("scifi-airbrush", "Sci-fi paperback airbrush", "1970s",
          "Smooth airbrushed science-fiction cover art: glowing gradient horizons, ringed planets, chrome and "
          "enamel spacecraft or megastructures inspired by the topic, star fields, soft lens glows and speed "
          "streaks; saturated magenta, cyan, orange and deep violet.", renderer="image"),
    Style("pixel-art", "8-bit pixel art", "1977–1990",
          "A scene made of chunky square pixels on a grid (each 'pixel' a 16 px rect, shape-rendering "
          "crispEdges), with a limited palette of about 12 colours, dithered checkerboard transitions in the sky, "
          "hard outlines of one darker shade, and simple sprite-like objects that represent the topic."),
    Style("vector-arcade", "Vector arcade", "1979–1983",
          "Glowing wireframe lines on pure black, as drawn by a vector-monitor arcade machine: thin bright "
          "outlines only (green, cyan, magenta, white), no fills, with a soft glow (feGaussianBlur behind the "
          "line). Perspective grid tunnels, polygon landscapes, rotating wireframe solids, starfields of dots."),
    Style("memphis", "Memphis design", "Italy, 1980s",
          "Playful postmodern: squiggles, confetti, zigzags, terrazzo speckles, triangles and circles scattered "
          "on pastel grounds (mint, pink, lavender, yellow) with black outlines and black-and-white stripe "
          "patterns. Deliberately clashing, energetic."),
    Style("risograph", "Risograph print", "1980s–present",
          "Two or three spot inks overprinting: fluorescent pink (#ff48b0), teal (#00838a), yellow; use "
          "mix-blend-mode multiply on overlapping shapes so overlaps darken. Grainy texture (feTurbulence noise "
          "masked lightly), slight misregistration, bold simple forms."),
    Style("paper-cut", "Layered paper-cut", "Contemporary craft",
          "Stacked layers of cut paper receding in depth: 5–7 wavy layered silhouettes, each a tone of one hue, "
          "lighter toward the back, with soft drop shadows (feDropShadow) between layers. Simple stylised "
          "motifs cut into the layers."),
)

BY_KEY = {s.key: s for s in STYLES}

# For readers: what the movement was. Shown in "About this banner"; never sent to the model.
ABOUT: dict[str, str] = {
    "cave-painting": "Paintings in caves such as Chauvet (about 36,000 years old) and Lascaux (about 17,000) in "
                     "France: animals in ochre and charcoal, often shaped around the bulges of the rock.",
    "egyptian": "Ancient Egyptian tomb painting kept the same rules for some 3,000 years: figures in horizontal "
                "registers, heads and legs in profile, shoulders and eye shown from the front.",
    "greek-black-figure": "Greek potters painted figures in a slip that fired black against the orange clay, then "
                          "scratched details through it. Athens made the technique famous in the 6th century BCE.",
    "nazca": "The Nazca people of southern Peru made giant figures and lines in the desert by moving the dark "
             "surface stones aside to show the paler ground. Many are only fully visible from the air.",
    "celtic-la-tene": "Iron Age Celtic art, named after a lake site in Switzerland: flowing spirals, triskeles and "
                      "S-curves on shields, neck rings and mirrors.",
    "roman-mosaic": "Romans covered floors and walls with tesserae, small cubes of stone and glass, from geometric "
                    "borders to sea creatures and hunting scenes. Many survive at Pompeii and around the Mediterranean.",
    "ukiyo-e": "Japanese woodblock prints of the Edo period (1603–1868), “pictures of the floating world”: landscapes, "
               "waves and city life printed in flat colour from carved blocks. They later shaped European modern art.",
    "art-nouveau": "An international style of about 1890–1910 that took its forms from nature: flowing “whiplash” "
                   "lines, plants and flowers, in posters, architecture and everyday objects.",
    "vienna-secession": "Artists who broke away from Vienna's academy in 1897 to unite fine and applied art. Gustav "
                        "Klimt's patterned gold surfaces are its best-known images.",
    "art-deco": "The streamlined, geometric glamour of the 1920s and 30s: sunbursts, zigzags and stepped forms in "
                "buildings, posters and design, celebrating machines and modern life.",
    "bauhaus": "The German art school (1919–1933) that joined art, craft and industry. Its designs reduce form to "
               "basic shapes and primary colours, with function first.",
    "de-stijl": "A Dutch movement (1917–1931) around Piet Mondrian and Theo van Doesburg that looked for universal "
                "harmony in straight lines, right angles and the three primary colours.",
    "constructivism": "Art in the service of society after the 1917 Russian Revolution: bold diagonals, red and black, "
                      "and machine-like forms in posters, typography and architecture.",
    "suprematism": "Kazimir Malevich's abstract art from 1915: pure geometric shapes floating in white space, meant to "
                   "express feeling rather than depict objects.",
    "kandinsky": "Wassily Kandinsky, a pioneer of abstract painting, treated colour and form like music: circles, "
                 "lines and angles arranged as visual rhythm.",
    "cut-outs": "In his last years (1940s–50s) Henri Matisse “drew with scissors”, cutting shapes from paper he had "
                "painted and arranging them into bright compositions.",
    "swiss": "The International Typographic Style of 1950s–60s Switzerland: grids, clarity and asymmetric layouts "
             "that still shape graphic design and signage today.",
    "op-art": "Optical art of the 1960s, pioneered by Victor Vasarely: patterns of lines and shapes that seem to "
              "move, swell or vibrate as you look at them.",
    "islamic-geometric": "A tradition of ornament from the 8th century on, built from interlacing stars and polygons "
                         "that repeat without end, in mosques, palaces and manuscripts.",
    "illuminated": "Handwritten books of medieval Europe, decorated (“illuminated”) with gold, bright pigments, "
                   "interlaced borders and ornamental initials.",
    "woodcut": "Prints cut into blocks of wood around 1500. Albrecht Dürer made the woodcut a fine art, modelling "
               "light and shadow purely with lines.",
    "pop-art": "Art of the 1950s–60s that borrowed from comics, advertising and mass printing. Roy Lichtenstein "
               "enlarged the printer's Ben-Day dots into a signature style.",
    "memphis": "A Milan design group (1981–1988) founded by Ettore Sottsass, whose bold, playful furniture and "
               "patterns rejected minimalist good taste.",
    "mid-century": "Illustration and design of the 1950s, full of atomic-age optimism: boomerangs, starbursts and "
                   "simplified shapes in warm, muted colours.",
    "risograph": "A Japanese stencil printer, first sold in 1986, taken up by artists and zine makers for its vivid "
                 "spot inks, grain and imperfect overlaps.",
    "blueprint": "From the 1840s engineering drawings were copied with the cyanotype process, giving white lines on "
                 "blue: the original blueprints.",
    "topographic": "Contour maps show terrain with lines of equal height. National surveys of the 19th century made "
                   "them the standard way to picture a landscape.",
    "paper-cut": "Paper cutting is a craft found in many cultures, from Chinese jianzhi to German Scherenschnitte. "
                 "Stacked layers of silhouettes create depth.",
    "impressionism": "French painting of the 1870s–80s that caught fleeting light with visible brushstrokes, often "
                     "painted outdoors.",
    "pointillism": "Georges Seurat's technique of small dots of pure colour that blend in the viewer's eye.",
    "turner": "J. M. W. Turner painted light, weather and atmosphere so freely that his late work approaches "
              "abstraction.",
    "ink-wash": "East Asian brush painting in black ink and water, valuing the spirit of a subject over its detail.",
    "haeckel": "Ernst Haeckel's Art Forms in Nature (1899–1904): detailed, symmetrical plates of radiolarians, "
               "jellyfish and other organisms.",
    "cyanotype": "A photographic process from 1842. Anna Atkins used it for the first book illustrated with "
                 "photographs, of botanical specimens.",
    "urnes": "The last Viking art style, named after the carved stave church at Urnes in Norway: slender, "
             "ribbon-like animals and snakes interlaced in loose figure-of-eight loops.",
    "stained-glass": "Gothic churches such as Saint-Denis and Chartres filled their windows with coloured glass held "
                     "in lead, turning walls into light. Rose windows are their great round showpieces.",
    "aztec-codex": "Painted screenfold books of Mexico before the Spanish conquest, on deerskin or bark paper, "
                   "recording calendars, history and ritual in pictures. Only a handful of them survive.",
    "ming-porcelain": "Cobalt blue painted under a clear glaze on white porcelain, perfected at Jingdezhen in the "
                      "Yuan and Ming dynasties and traded worldwide. It inspired Dutch Delftware.",
    "russian-icon": "Russian icons were painted in egg tempera on gold-ground panels. Andrei Rublev (c. 1360–1430) "
                    "is the best-known master; stylised hills and reverse perspective make space feel spiritual.",
    "ebru": "Turkish paper marbling: colours sprinkled on thickened water, combed into patterns and lifted onto "
            "paper. Europe called it “Turkish paper”; UNESCO lists it as intangible heritage.",
    "leonardo": "Leonardo da Vinci filled thousands of notebook pages with studies of machines, water, anatomy and "
                "plants, drawn in ink and chalk and annotated in mirror writing.",
    "persian-miniature": "Small, jewel-like paintings illustrating Persian poetry and history, at their height in "
                         "16th-century Safavid Iran: flat bright colour, gold skies and many viewpoints at once.",
    "kuba-textile": "The Kuba kingdom of central Congo is known for raffia cloth embroidered with geometric patterns "
                    "that shift and break unexpectedly. Henri Matisse collected them.",
    "rinpa": "A Japanese school founded around 1600 by Hon'ami Kōetsu and Tawaraya Sōtatsu and revived by Ogata "
             "Kōrin: bold, decorative irises, waves and plum trees on gold-leaf screens.",
    "rembrandt": "Rembrandt van Rijn, master of the Dutch Golden Age, used chiaroscuro, a strong contrast of light "
                 "and dark, so his subjects emerge glowing from deep brown shadow.",
    "papel-picado": "Mexican “perforated paper”: tissue-paper flags cut with intricate patterns and strung over "
                    "streets for fiestas and the Day of the Dead.",
    "ledger-art": "Plains peoples such as the Lakota, Cheyenne and Kiowa drew in ledger books, the account books of "
                  "traders and the army, carrying on the picture stories once painted on hides. Native artists "
                  "still work in it today.",
    "arts-and-crafts": "William Morris led the Arts and Crafts movement against cheap machine-made goods. His "
                       "wallpapers and textiles weave birds and plants into dense repeating patterns.",
    "van-gogh": "Vincent van Gogh painted with thick, rhythmic strokes and intense colour. In his last four years, in "
                "France, he made the works, like The Starry Night, that define Post-Impressionism.",
    "futurism": "An Italian movement launched by a 1909 manifesto that celebrated speed, machines and the modern "
                "city, painting motion as repeated, overlapping forms.",
    "dazzle": "In the First World War, ships were painted in clashing stripes and angles. It did not hide them; it "
              "made their course and speed hard for a submarine to judge.",
    "wpa-poster": "The New Deal's Works Progress Administration paid artists to make silkscreen posters for national "
                  "parks, public health and the arts. Hundreds are now held by the Library of Congress.",
    "drip-painting": "Jackson Pollock laid canvases on the floor and poured and flung paint across them, so the act "
                     "of painting itself became the subject.",
    "polish-poster": "Polish designers turned film and theatre posters into an art form, with painterly, surreal and "
                     "witty images in place of studio photographs.",
    "hard-edge": "Painters of the late 1950s and 60s made large canvases of flat colour with crisp edges, so colour "
                 "and shape alone carry the work.",
    "psychedelic": "Posters for San Francisco's dance halls in the late 1960s used melting, swirling forms and "
                   "clashing colours, drawn from Art Nouveau and Op Art, that seem to vibrate.",
    "supergraphics": "Designers of the late 1960s and 70s painted giant stripes and arcs across walls and buildings "
                     "to change how a space felt; the look spread to 70s interiors and branding.",
    "scifi-airbrush": "Paperback and album covers of the 1970s used the airbrush for smooth chrome, glowing planets "
                      "and impossible spacecraft.",
    "pixel-art": "Early computers and game consoles could show only a few colours at low resolution, so artists "
                 "placed every pixel by hand and used dithering to fake extra shades.",
    "vector-arcade": "Arcade games such as Asteroids and Tempest drew glowing lines directly with the beam of a vector "
                     "monitor instead of pixels, giving sharp, bright wireframes on black.",
}


# The picker groups styles by period: each entry is (name, span, first style of the period).
PERIODS: tuple[tuple[str, str, str], ...] = (
    ("The ancient world", "before 500 CE", "cave-painting"),
    ("Medieval to early modern", "500–1700", "illuminated"),
    ("The long nineteenth century", "1800–1910", "papel-picado"),
    ("Early modernism", "1909–1945", "futurism"),
    ("Post-war to today", "1947–present", "drip-painting"),
)


def period(key: str) -> tuple[str, str]:
    """The (name, span) of the period a style belongs to."""
    keys = [s.key for s in STYLES]
    return [(name, span) for name, span, first in PERIODS if keys.index(first) <= keys.index(key)][-1]


def swatch_file(key: str) -> Path | None:
    for ext in ("svg", "webp"):
        f = SWATCH_DIR / f"{key}.{ext}"
        if f.is_file():
            return f
    return None


def swatch_url(key: str) -> str | None:
    f = swatch_file(key)
    return f"/api/banner-styles/{key}/swatch?v={int(f.stat().st_mtime)}" if f else None


def image_renderer() -> str | None:
    """Name of the installed raster image renderer, or None when there is none."""
    from intelligence.services import image_render

    return image_render.configured()


def available(excluded: list[str] | None = None) -> list[Style]:
    ex = set(excluded or [])
    raster = image_renderer() is not None
    return [s for s in STYLES if s.key not in ex and (s.renderer == "svg" or raster)]


def pick(recent: list[str], excluded: list[str] | None = None, rng: random.Random | None = None,
         in_use: list[str] | None = None) -> Style:
    """Random style. Avoids the topic's recent styles and, while enough remain, styles other topics
    in the workspace already show, so a wiki page of banners looks varied."""
    pool = available(excluded) or available()
    for avoid in ({*recent, *(in_use or [])}, set(recent)):
        fresh = [s for s in pool if s.key not in avoid]
        if fresh:
            return (rng or random).choice(fresh)
    return (rng or random).choice(pool)
