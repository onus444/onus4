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
    },
    entry_points={"console_scripts": ["onus4=cli:main"]},
)
