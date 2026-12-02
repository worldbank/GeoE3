---
hide:
  - navigation
  - toc
---

<div class="kz-hero" markdown>

<div class="kz-hero__media" markdown>
![A diverse group of people connected by a winding road through infrastructure: wind turbines, schools, clinics, transport, housing. Illustrates the spatial factors the GeoWEAF framework scores.](images/framework.png)
</div>

<div class="kz-hero__content" markdown>

<span class="kz-eyebrow">WORLD BANK GROUP &middot; GEOE3</span>

# Geospatial Enabling Environments for Employment (GeoE3)

An innovative framework and a QGIS plugin that helps you identify the spatial
barriers that limit people’s opportunities, so you can see exactly where to
invest to close the gap.

<div class="kz-cta" markdown>
[:material-rocket-launch: Get Started](training/installation.md){ .kz-cta__primary }
[:material-school: Training Walkthrough](training/index.md){ .kz-cta__secondary }
[:simple-github: GitHub](https://github.com/worldbank/GeoE3){ .kz-cta__secondary }
</div>

</div>

</div>

## Welcome to GeoE3

Developed by the World Bank Group, **GeoE3 (The Geospatial Enabling Environments
for Employment Spatial Tool)** is a powerful and user-friendly open-source
spatial mapping tool that enables a comprehensive analysis of how various
spatial factors influence employment and business opportunities in any
geographic area of interest.

By using this tool, you can identify key areas for intervention, make
data-driven decisions, and ultimately work toward creating more equitable
job opportunities for people across different regions.

### What it is

GeoE3 a QGIS plugin that implements the World Bank's GeoWEAF
framework. It combines contextual, accessibility and place-characterization
data (childcare, safety, transport, digital inclusion, environmental hazards
and more) into a single enablement score for every cell of a study area.

The tools can be used at different spatial scales: a city, a whole country, or a
greater region. The output tells you where conditions already
support employment, and which specific missing piece of infrastructure
would raise the score where it's weakest. That could be a clinic, a bus route,
or broadband internet access.

### The GeoWEAF framework

The Geospatial Women's Employment Analytical Framework (GeoWEAF) groups 15
factors, both spatial and non-spatial, into the three dimensions GeoE3
scores: Contextual, Accessibility and Place Characterization.

<p align="center">
  <img src="images/legacy/GeoWEAF.png" alt="The GeoWEAF framework: Contextual, Accessibility and Place Characterization dimensions, each made up of several factors such as Active Transport, Digital Inclusion, Education Level and Access to Health Facilities." style="max-width:500px;">
</p>

- [The framework and the theory](about/background.md)
- [Methodology Report and citing GeoE3](about/citation.md)

## What's in the box

<div class="grid cards" markdown>

-   :material-map-marker-radius:{ .lg .middle } **Dimensions**

    Contextual, Accessibility and Place Characterization factors combine into
    one enablement score per cell.

    [:octicons-arrow-right-24: Walk through a real analysis](training/index.md)

-   :material-download-network:{ .lg .middle } **Built-in data collection**

    OpenStreetMap, GHSL settlement data and Ookla broadband coverage can be downloaded
    straight into the project automatically.

    [:octicons-arrow-right-24: Data collection](training/datacollection.md)

-   :material-chart-areaspline:{ .lg .middle } **Insights that drive investment**

    Combine population distribution with enablement scores to flag the
    highest-impact places to act.

    [:octicons-arrow-right-24: Viewing your results](training/insights.md)

-   :material-puzzle-outline:{ .lg .middle } **A QGIS plugin**

    Installs from the QGIS Plugin Manager.

    [:octicons-arrow-right-24: Installation](training/installation.md)

</div>

<p align="center">
  <img src="images/geoe3-marquee.gif" alt="GeoE3 running in QGIS: selecting indicators in the model tree and watching the enablement score map update" style="max-width:100%;">
</p>

## Learn more

- [The GeoWEAF framework and the theory behind it](about/background.md)
- [Who built GeoE3 and why](about/acknowledgements.md)
- [Research and blog posts using GeoE3](about/media.md)
