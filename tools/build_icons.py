"""Íconos de Spawn Cloud a partir de Fluent Emoji 3D de Microsoft (licencia MIT).

https://github.com/microsoft/fluentui-emoji

Copia cada emoji a frontend/img/icons/<nombre>.png (256x256) y arma
composiciones propias: las computadoras de los planes, la calavera en llamas y
las teclas de encender/apagar.
La página y los correos usan los mismos PNG.

    git clone --depth 1 --filter=blob:none --sparse https://github.com/microsoft/fluentui-emoji
    cd fluentui-emoji && git sparse-checkout set --no-cone /LICENSE /assets/
    python tools/build_icons.py ruta/a/fluentui-emoji [--sheet]
"""

import os
import shutil
import sys

from PIL import Image, ImageDraw

# nombre en Spawn Cloud -> carpeta en fluentui-emoji/assets
EMOJI = {
    "logo": "Cloud",
    "java": "Hot beverage",       # taza genérica para "Java Edition" (no es el logo de Java)
    "pc_basico": "Laptop",
    "peaceful": "Ewe",
    "easy": "Ghost",
    "normal": "Person zombie",
    "hard": "Smiling face with horns",
    "survival": "Red heart",
    "creative": "Artist palette",
    "adventure": "Compass",
    "spectator": "Eye",
    "world": "Globe showing americas",
    "chest": "Floppy disk",            # copias de seguridad (el clásico "guardar")
    "coin": "Coin",
    "server": "Joystick",
    "box": "Package",                  # almacenamiento
    "scroll": "Scroll",
    "warning": "Warning",
    "pvp": "Crossed swords",
    "wing": "Wing",
    "flame": "Fire",
    "terminal": "Control knobs",       # bloques de comandos
    "shield": "Shield",
    "telescope": "Telescope",
    "gear": "Gear",
    "hourglass": "Hourglass not done",
    "lock": "Locked",
    "door": "Prohibited",              # expulsar a quien no esté en la lista blanca
    "tower": "Castle",
    "seed": "Seedling",
    "mountain": "Snow-capped mountain",
    "chat": "Speech balloon",
    "crown": "Crown",
    "pin": "Round pushpin",
    "modpack": "Card file box",        # listas de mods (pestaña Modpacks)
    "ai": "Sparkles",                  # modpacks con IA
    "shield": "Shield",                # protección contra uso indebido
    "forge": "Hammer and wrench",
    "terms": "Page facing up",         # términos y condiciones
}


def load(repo: str, folder: str) -> Image.Image:
    name = folder.lower().replace(" ", "_")
    return Image.open(os.path.join(repo, "assets", folder, "3D", f"{name}_3d.png")).convert("RGBA")


def place(canvas: Image.Image, img: Image.Image, scale: float, x: int, y: int) -> None:
    size = round(256 * scale)
    canvas.alpha_composite(img.resize((size, size), Image.LANCZOS), (x, y))


def power_key(base: Image.Image) -> Image.Image:
    """Tecla de color con el símbolo de encendido (⏻) dibujado en blanco encima."""
    s = 4  # se dibuja a 4x y se reduce para que los bordes salgan suaves
    w = 256 * s
    over = Image.new("RGBA", (w, w))
    d = ImageDraw.Draw(over)
    c, r, line, white = w // 2, int(w * .22), int(w * .055), (255, 255, 255, 240)
    d.arc([c - r, c - r + int(w * .02), c + r, c + r + int(w * .02)], start=-60, end=240, fill=white, width=line)
    d.rounded_rectangle([c - line // 2, c - r - int(w * .06), c + line // 2, c], radius=line // 2, fill=white)
    out = base.resize((256, 256), Image.LANCZOS)
    out.alpha_composite(over.resize((256, 256), Image.LANCZOS))
    return out


def compositions(repo: str) -> dict:
    """Planes (entre mejor el plan, mejor el equipo), jugadores máximos, descargar y Extremo."""
    desktop, keyboard = load(repo, "Desktop computer"), load(repo, "Keyboard")
    gamepad, sparkles = load(repo, "Video game"), load(repo, "Sparkles")
    skull, fire = load(repo, "Skull"), load(repo, "Fire")
    out = {}

    c = Image.new("RGBA", (256, 256))
    place(c, desktop, .86, 18, 0)
    place(c, keyboard, .52, 112, 124)
    out["pc_medio"] = c

    c = Image.new("RGBA", (256, 256))
    place(c, desktop, .82, 22, 4)
    place(c, keyboard, .46, 0, 140)
    place(c, gamepad, .5, 128, 128)
    place(c, sparkles, .38, 158, 0)
    out["pc_alto"] = c

    # Jugadores máximos: dos controles = multijugador
    c = Image.new("RGBA", (256, 256))
    place(c, gamepad, .7, 0, 10)
    place(c, gamepad, .7, 76, 76)
    out["players"] = c

    # Descargar modpack: caja con flecha
    c = Image.new("RGBA", (256, 256))
    place(c, load(repo, "Package"), .82, 0, 0)
    place(c, load(repo, "Down arrow"), .51, 126, 126)
    out["download"] = c

    c = Image.new("RGBA", (256, 256))
    place(c, fire, 1.0, 0, -6)
    place(c, skull, .66, 44, 82)
    out["hardcore"] = c

    # Botones del servidor: tecla verde para encender, roja para apagar
    out["power_on"] = power_key(load(repo, "Green square"))
    out["power_off"] = power_key(load(repo, "Red square"))
    return out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        raise SystemExit(__doc__)
    repo = args[0]
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "frontend", "img")
    out = os.path.join(root, "icons")
    os.makedirs(out, exist_ok=True)

    images = {name: load(repo, folder) for name, folder in EMOJI.items()}
    images.update(compositions(repo))
    for name, img in images.items():
        img.save(os.path.join(out, f"{name}.png"), optimize=True)
    images["logo"].resize((64, 64), Image.LANCZOS).save(os.path.join(root, "favicon.png"))
    # La licencia MIT pide incluir el aviso junto con los archivos
    shutil.copy(os.path.join(repo, "LICENSE"), os.path.join(out, "LICENSE-fluentui-emoji.txt"))

    if "--sheet" in sys.argv:
        names = sorted(images)
        cols, size = 8, 150
        sheet = Image.new("RGBA", (cols * size, ((len(names) + cols - 1) // cols) * size), "#121f37")
        for i, name in enumerate(names):
            sheet.alpha_composite(images[name].resize((136, 136), Image.LANCZOS),
                                  ((i % cols) * size + 7, (i // cols) * size + 7))
        sheet.save("/tmp/icons_sheet.png")
    print(f"{len(images)} íconos generados")


if __name__ == "__main__":
    main()
