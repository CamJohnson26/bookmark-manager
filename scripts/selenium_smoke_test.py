import os
import subprocess
import sys
from pathlib import Path


from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

from selenium import webdriver
from selenium.webdriver.firefox.options import Options
from selenium.webdriver.firefox.service import Service


load_dotenv(PROJECT_DIR / ".env")
driver_path = os.getenv("GECKODRIVER_PATH", "/usr/local/bin/geckodriver")
options = Options()
options.add_argument("-headless")
service = Service(executable_path=driver_path, log_output=subprocess.STDOUT)
browser = None

try:
    browser = webdriver.Firefox(service=service, options=options)
    print(browser.capabilities["browserVersion"])
finally:
    if browser is not None:
        browser.quit()
    else:
        service.stop()
