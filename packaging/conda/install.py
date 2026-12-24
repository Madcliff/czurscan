"""Run by rattler-build: put the staged files in the package."""
import os
import shutil

prefix, site = os.environ["PREFIX"], os.environ["SP_DIR"]
shutil.copytree("app", os.path.join(prefix, "share", "czurscan", "app"))
menu = os.path.join(prefix, "Menu")
os.makedirs(menu, exist_ok=True)
shutil.copy("menu.json", os.path.join(menu, "czurscan_menu.json"))
for ext in ("png", "ico", "icns"):
    shutil.copy("czurscan." + ext, menu)
os.makedirs(site, exist_ok=True)
shutil.copy("czurscan_launch.py", site)
