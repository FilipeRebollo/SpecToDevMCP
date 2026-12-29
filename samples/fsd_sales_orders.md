# FSD: Sales Order Net Value

> SAMPLE. This specification is invented for demonstrations and tests. It is not a customer document.

## 1. Purpose

Sales controlling needs the net value of sales orders per order item in SAP Datasphere.

## 2. Output fields

| Field | Data type | Description |
|---|---|---|
| Sales Order | Char(10) | Number of the sales order |
| Order Item | Char(6) | Number of the order item |
| Order Date | Date | Date on which the order was created |
| Customer | Char(10) | Customer number of the sold-to party |
| Customer Country | Char(3) | Country of the customer |
| Quantity | Decimal(15,3) | Ordered quantity |
| Net Value | Decimal(15,2) | Quantity multiplied by net price |

## 3. Business rules

- Net Value is calculated as quantity multiplied by net price.
- Rejected order items are excluded. An item is rejected when its rejection reason is filled.

## 4. Granularity

The result has one row per sales order and order item.

## 5. Data sources

| Source | System | Content |
|---|---|---|
| Sales order header | SAP S/4HANA | One row per sales order |
| Sales order item | SAP S/4HANA | One row per order item |
| Customer master | SAP S/4HANA | One row per customer |

## 6. Refresh

The data is refreshed once per day before 07:00.
