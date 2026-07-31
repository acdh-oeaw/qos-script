from setuptools import setup, find_packages


setup(
    name="acdh-qos-script",
    version="1.0.0",
    packages=find_packages(),
    scripts=['scripts/qos-script-update-redmine'],
    python_requires=">=3.11",
    install_requires=[
        "requests>=2.32,<3",
        "PyYAML>=6,<7",
        "beautifulsoup4>=4.12,<5",
        "aiohttp>=3.10,<4",
        "kubernetes>=30,<36",
        "playwright>=1.45,<2",
    ],
    author="Mateusz Zoltak",
    author_email="mzoltak@oeaw.ac.at",
    description="Package keeping ACDH's Redmine services registry up to date",
    license="MIT",
    project_urls={
        "Bug Tracker": "https://github.com/acdh-oeaw/qos-script/issues",
        "Source Code": "https://github.com/acdh-oeaw/qos-script"
    }
)
