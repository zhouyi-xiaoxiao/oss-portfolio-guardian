from setuptools import find_packages, setup

setup(
    name="oss-portfolio-guardian",
    version="0.1.0",
    description="Read-only, dependency-free health reports for open-source portfolios",
    long_description=open("README.md", encoding="utf-8").read(),
    long_description_content_type="text/markdown",
    license="MIT",
    author="Zhouyi Xiaoxiao",
    python_requires=">=3.9",
    package_dir={"": "src"},
    packages=find_packages("src"),
    entry_points={"console_scripts": ["oss-guardian=oss_portfolio_guardian.cli:main"]},
)
