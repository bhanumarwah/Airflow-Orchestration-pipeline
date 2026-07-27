# Airflow-Orchestration-pipeline

## MGNREGA Data Scraper

A modular, database-driven web scraping system for extracting reports from the **Mahatma Gandhi National Rural Employment Guarantee Act (MGNREGA)** public reporting portal (`nreganarep.nic.in`). The system supports multiple report types (MPR, Age-wise Employment, Work Demand Pattern, etc.), stores results in PostgreSQL, and tracks scraping status per report.


## Overview

MGNREGA publishes numerous statistical reports (employment data, payment status, demand patterns, age-wise registration, etc.) through dynamically rendered ASP.NET pages. This project automates the retrieval of those reports using a combination of:

- **Selenium** — for pages requiring JavaScript rendering, radio-button/dropdown interaction (e.g., Age-wise Employment report)
- **Requests + BeautifulSoup** — for simpler, static HTML reports (via `BaseScraper`)
- **PostgreSQL** — as the persistence layer, with each report type mapped to its own table
- **A report registry table** (`nrega_report_records`) — which drives *what* gets scraped, *how*, and tracks *status*

The system is designed to run unattended (e.g., via cron or a scheduler) and process all reports currently marked `IN_PROGRESS` in the database for a given financial year.

## Architecture

```
                        ┌─────────────────────┐
                        │  nrega_report_records│  (report registry / config)
                        └──────────┬───────────┘
                                   │
                                   ▼
                        ┌─────────────────────┐
                        │      main.py         │  (orchestrator)
                        └──────────┬───────────┘
                                   │
              ┌────────────────────┼────────────────────┐
              ▼                    ▼                    ▼
      ┌───────────────┐   ┌────────────────┐   ┌──────────────────┐
      │ NREGAScraper  │   │  MPRScraper    │   │   AgeScraper      │ .......
      │ (report_scrapers)│ (mpr_scraper)  │   │  (age_scraper)    │
      └───────┬───────┘   └───────┬────────┘   └────────┬─────────┘
              │                   │                      │
              └───────────────────┴──────────────────────┘
                                   │
                                   ▼
                        ┌─────────────────────┐
                        │    BaseScraper       │  (shared HTTP/session logic)
                        └──────────┬───────────┘
                                   │
                                   ▼
                        ┌─────────────────────┐
                        │     database.py      │  (PostgreSQL access layer)
                        └─────────────────────┘
```

Each scraper subclass implements a `scrape_data()` method. `main.py` selects the correct scraper based on the `Report_name` field of each pending report and hands off control, then records success/failure back into `nrega_report_records`.

## Project Structure

```
.
├── main.py                  # Orchestrator: fetches pending reports, dispatches to scrapers
├── config.py                 # DB config, logging config, scraper constants, financial year helper
├── database.py                # PostgreSQL access layer (Database class)
├── base_scraper.py            # Shared base class (requests/session, retries, text cleaning)
├── age_scraper.py              # Selenium-based scraper: Age-wise Registered & Employed Persons
├── mpr_scraper.py              # Scraper: Monthly Progress Report (MPR) [not shown in repo excerpt]
├── report_scrapers.py          # Generic NREGAScraper implementation [not shown in repo excerpt]
├── work_demand_pattern.py      # Scraper: Work Demand & Employment pattern report
├── requirements.txt            # Python dependencies
└── README.md
```

> **Note:** `mpr_scraper.py`, `report_scrapers.py`, and `work_demand_pattern.py` are referenced by `main.py` but should be included in your repo alongside this README. Update the structure above if your actual filenames differ.

## Prerequisites

- Python 3.9+
- PostgreSQL 12+
- Google Chrome (for Selenium-based scrapers)
- ChromeDriver (auto-managed via `webdriver-manager`)
