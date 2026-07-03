from setuptools import find_packages, setup

setup(
    name="onus4",
    version="0.1.0",
    description="Modular prediction-market intelligence system",
    packages=find_packages(exclude=["tests", "tests.*"]),
    py_modules=["cli"],
    python_requires=">=3.10",
    install_requires=[
        "requests>=2.31",
        "python-dotenv>=1.0",
    ],
    extras_require={
        "ai": ["anthropic>=0.40"],
        "live": ["cryptography>=42.0"],
        "dev": ["pytest>=8.0"],
        # Local dashboard process (`python -m dashboard`). HTMX/Plotly/Tailwind
        # are CDN-loaded — no JS build, no node_modules.
        "dashboard": ["fastapi>=0.115", "uvicorn[standard]>=0.32", "jinja2>=3.1"],
    },
    entry_points={"console_scripts": [
        "onus4=cli:main",
        # The public read-only feed route a consumer product (Parlay Bay) reads.
        # Needs the `dashboard` extra (fastapi + uvicorn).
        "onus4-feed=output_feed.__main__:main",
    ]},
)
