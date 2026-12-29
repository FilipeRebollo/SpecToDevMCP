# Datasphere guidelines

> SAMPLE. These rules are invented for demonstrations and tests. Replace this file with your customer's documents.

## 1. Layers

- The harmonization layer cleans and combines source data. Its objects are in space SALES_DEV.
- The reporting layer holds analytic models only. Its objects are in space SALES_DEV.
- Reporting objects read from the harmonization layer.

## 2. Object names

- Fact views in the harmonization layer start with HL_F_ and use capital letters.
- Analytic models start with RL_AM_ and use capital letters.

## 3. Column names

- Technical column names use capital letters, digits and underscores.

## 4. Business names

- Business names are clear to a business user and avoid abbreviations.
