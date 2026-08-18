-- ---------------------------------------------------------------------------
-- Quick-commerce price panel — MySQL schema
-- ---------------------------------------------------------------------------
--   mysql -u root -p < sql/schema.sql
--   python load_mysql.py
--
-- Star schema: one fact table of price observations, small dimensions around
-- it. The CSV is a flat file where every row repeats the product name, brand,
-- category and pack size — fine for pandas, wasteful and error-prone in a
-- database, because the same product can end up with two spellings and no
-- constraint stops it.
--
-- The views at the bottom are what Power BI connects to. Putting the join and
-- aggregation logic in SQL rather than DAX keeps the dashboard thin and makes
-- the numbers reproducible outside Power BI.
-- ---------------------------------------------------------------------------

CREATE DATABASE IF NOT EXISTS qcommerce
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE qcommerce;

-- -- dimensions ---------------------------------------------------------------

CREATE TABLE IF NOT EXISTS platform (
  platform_id   TINYINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  name          VARCHAR(32) NOT NULL UNIQUE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS store_area (
  area_id       SMALLINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  platform_id   TINYINT UNSIGNED NOT NULL,
  pincode       VARCHAR(10)  NOT NULL,
  city          VARCHAR(64),
  -- The label the platform itself resolved to: Zepto reports a municipal ward
  -- ("Ward 180"), Blinkit a locality. Storing the platform's own label rather
  -- than ours keeps the data honest about which dark store served the prices.
  store_label   VARCHAR(128) NOT NULL,
  UNIQUE KEY uq_area (platform_id, pincode, store_label),
  FOREIGN KEY (platform_id) REFERENCES platform(platform_id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS product (
  product_id    INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  platform_id   TINYINT UNSIGNED NOT NULL,
  sku_id        VARCHAR(96)  NOT NULL,      -- platform's own id (pvid / numeric)
  sku_name      VARCHAR(512) NOT NULL,
  brand         VARCHAR(128),
  category      VARCHAR(64),
  pack_text     VARCHAR(128),
  qty_base      DECIMAL(12,3),              -- normalised to g / ml / piece
  unit_base     VARCHAR(8),
  UNIQUE KEY uq_product (platform_id, sku_id),
  KEY ix_product_cat (category),
  KEY ix_product_brand (brand),
  FOREIGN KEY (platform_id) REFERENCES platform(platform_id)
) ENGINE=InnoDB;

-- -- fact ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS price_observation (
  obs_id        BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  product_id    INT UNSIGNED NOT NULL,
  area_id       SMALLINT UNSIGNED NOT NULL,
  observed_at   DATETIME NOT NULL,
  observed_date DATE NOT NULL,
  daypart       ENUM('morning','evening') NOT NULL,
  selling_price DECIMAL(10,2),              -- NULL when out of stock
  mrp           DECIMAL(10,2),
  discount_pct  DECIMAL(6,2),
  price_per_100 DECIMAL(12,4),              -- per 100g / 100ml / per piece
  in_stock      TINYINT(1) NOT NULL DEFAULT 1,
  is_sponsored  TINYINT(1) NOT NULL DEFAULT 0,
  listing_rank  SMALLINT UNSIGNED,
  eta_minutes   SMALLINT UNSIGNED,
  -- One row per product per area per snapshot. Re-running a snapshot must not
  -- duplicate history, so the loader relies on this key with INSERT IGNORE.
  UNIQUE KEY uq_obs (product_id, area_id, observed_at),
  KEY ix_obs_date (observed_date),
  KEY ix_obs_product_date (product_id, observed_date),
  FOREIGN KEY (product_id) REFERENCES product(product_id),
  FOREIGN KEY (area_id)    REFERENCES store_area(area_id)
) ENGINE=InnoDB;

-- -- cross-platform matches ---------------------------------------------------

CREATE TABLE IF NOT EXISTS product_match (
  match_id       INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  product_a      INT UNSIGNED NOT NULL,
  product_b      INT UNSIGNED NOT NULL,
  id_containment DECIMAL(4,3),              -- name overlap excluding brand
  brand_agrees   TINYINT(1),
  -- 'y' / 'n' from manual review, NULL if never reviewed. Analysis excludes
  -- 'n'; keeping the distinction between "checked and good" and "not checked"
  -- is what lets the writeup state how much of the sample is verified.
  verified       CHAR(1),
  UNIQUE KEY uq_match (product_a, product_b),
  FOREIGN KEY (product_a) REFERENCES product(product_id),
  FOREIGN KEY (product_b) REFERENCES product(product_id)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------------
-- Views — connect Power BI to these, not to the base tables.
-- ---------------------------------------------------------------------------

-- Flat observation view: one row per price reading, fully denormalised.
CREATE OR REPLACE VIEW v_observations AS
SELECT
    o.obs_id, o.observed_date, o.observed_at, o.daypart,
    pl.name        AS platform,
    a.pincode, a.city, a.store_label,
    p.sku_id, p.sku_name, p.brand, p.category,
    p.pack_text, p.qty_base, p.unit_base,
    o.selling_price, o.mrp, o.discount_pct, o.price_per_100,
    o.in_stock, o.is_sponsored, o.listing_rank, o.eta_minutes
FROM price_observation o
JOIN product     p  ON p.product_id  = o.product_id
JOIN store_area  a  ON a.area_id     = o.area_id
JOIN platform    pl ON pl.platform_id = p.platform_id;

-- Latest price per product per area — the basis for any "current price" figure.
CREATE OR REPLACE VIEW v_latest_price AS
SELECT o.*
FROM price_observation o
JOIN (
    SELECT product_id, area_id, MAX(observed_at) AS max_at
    FROM price_observation
    GROUP BY product_id, area_id
) last ON last.product_id = o.product_id
      AND last.area_id    = o.area_id
      AND last.max_at     = o.observed_at;

-- THE headline view: same product, both platforms, same day.
--
-- Prices are averaged across service areas FIRST. Joining latest prices
-- directly would produce one row per area-pair — 3 Zepto areas against 3
-- Blinkit areas is 9 rows for a single product comparison, silently inflating
-- every count by an order of magnitude. Areas price almost identically within
-- a city, so a per-day average is the right unit for cross-platform work.
--
-- Rejected matches are excluded; unreviewed ones are kept and flagged.
CREATE OR REPLACE VIEW v_daily_product_price AS
SELECT
    o.product_id,
    o.observed_date,
    AVG(o.selling_price) AS price,
    AVG(o.mrp)           AS mrp,
    AVG(o.discount_pct)  AS discount_pct,
    COUNT(*)             AS areas_observed
FROM price_observation o
WHERE o.selling_price IS NOT NULL
GROUP BY o.product_id, o.observed_date;

CREATE OR REPLACE VIEW v_price_gap AS
SELECT
    m.match_id,
    da.observed_date,
    pa.name        AS platform_a,
    pb.name        AS platform_b,
    ra.sku_name    AS name_a,
    rb.sku_name    AS name_b,
    ra.category,
    ra.brand,
    ra.qty_base, ra.unit_base,
    da.price AS price_a,
    db.price AS price_b,
    (da.price - db.price)                        AS gap_abs,
    (da.price - db.price) / db.price * 100       AS gap_pct,
    CASE
      WHEN ABS(da.price - db.price) < 0.01 THEN 'same'
      WHEN da.price < db.price THEN pa.name
      ELSE pb.name
    END                                          AS cheaper_platform,
    m.verified,
    m.id_containment
FROM product_match m
JOIN product  ra ON ra.product_id = m.product_a
JOIN product  rb ON rb.product_id = m.product_b
JOIN platform pa ON pa.platform_id = ra.platform_id
JOIN platform pb ON pb.platform_id = rb.platform_id
JOIN v_daily_product_price da ON da.product_id = m.product_a
JOIN v_daily_product_price db ON db.product_id = m.product_b
                             AND db.observed_date = da.observed_date
WHERE COALESCE(m.verified, 'y') <> 'n';

-- Discount depth by platform and category.
CREATE OR REPLACE VIEW v_discount_depth AS
SELECT
    pl.name AS platform,
    p.category,
    o.observed_date,
    COUNT(*)                                              AS skus_priced,
    SUM(o.mrp IS NOT NULL AND o.mrp > o.selling_price)    AS skus_discounted,
    AVG(CASE WHEN o.mrp > o.selling_price THEN o.discount_pct END) AS avg_discount_pct
FROM v_latest_price o
JOIN product  p  ON p.product_id  = o.product_id
JOIN platform pl ON pl.platform_id = p.platform_id
WHERE o.selling_price IS NOT NULL
GROUP BY pl.name, p.category, o.observed_date;

-- Availability by platform, category and day.
CREATE OR REPLACE VIEW v_availability AS
SELECT
    pl.name AS platform,
    p.category,
    o.observed_date,
    COUNT(*)                     AS observations,
    AVG(o.in_stock) * 100        AS in_stock_pct
FROM price_observation o
JOIN product  p  ON p.product_id  = o.product_id
JOIN platform pl ON pl.platform_id = p.platform_id
GROUP BY pl.name, p.category, o.observed_date;

-- Price CHANGES over time — the view that matters once weeks accumulate.
-- Empty and uninteresting on a few days of data; that is expected.
CREATE OR REPLACE VIEW v_price_changes AS
SELECT
    pl.name AS platform,
    p.category, p.sku_name, a.store_label,
    o.observed_date,
    o.selling_price,
    LAG(o.selling_price) OVER w                                   AS prev_price,
    o.selling_price - LAG(o.selling_price) OVER w                 AS change_abs,
    (o.selling_price / NULLIF(LAG(o.selling_price) OVER w, 0) - 1) * 100 AS change_pct
FROM price_observation o
JOIN product    p  ON p.product_id  = o.product_id
JOIN store_area a  ON a.area_id     = o.area_id
JOIN platform   pl ON pl.platform_id = p.platform_id
WHERE o.selling_price IS NOT NULL
WINDOW w AS (PARTITION BY o.product_id, o.area_id ORDER BY o.observed_at);
