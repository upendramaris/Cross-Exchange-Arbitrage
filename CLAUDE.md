# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Cross-Exchange-Arbitrage is a cryptocurrency arbitrage trading system designed to identify and exploit price differences across multiple exchanges.

## Current Status

This is a newly initialized repository. The codebase structure and tooling have not been established yet. When development begins, this file should be updated with:

- Build and test commands
- Code architecture and key components (e.g., exchange connectors, arbitrage detection engine, order execution system)
- Development setup instructions (dependencies, API key configuration, testing strategy)
- Important architectural decisions and patterns used in the implementation

## Notes for Future Development

When implementing this system, key architectural considerations typically include:

- **Exchange Integration**: Modular connector design for different exchange APIs
- **Price Monitoring**: Real-time price feed aggregation and normalization
- **Arbitrage Detection**: Algorithm for identifying profitable opportunities across exchanges
- **Order Execution**: Fast, reliable order placement and tracking
- **Risk Management**: Position limits, exposure controls, and safety mechanisms
- **Configuration Management**: Secure handling of API credentials and trading parameters
