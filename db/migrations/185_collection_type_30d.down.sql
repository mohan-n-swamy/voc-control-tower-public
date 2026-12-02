-- 185 down — drop the collection-type split table. Data is a nightly-rebuilt
-- projection of Snowflake; nothing durable is lost on drop.
DROP TABLE IF EXISTS specialist.collection_type_30d;
