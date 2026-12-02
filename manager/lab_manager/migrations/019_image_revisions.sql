-- The first revision keeps the ID already stored in lab definitions and captures.
CREATE TABLE image_revisions (
    id text PRIMARY KEY,
    family text NOT NULL,
    file text NOT NULL,
    description jsonb NOT NULL,
    retired_at timestamptz,
    unused_since timestamptz,
    sealed boolean NOT NULL DEFAULT false,
    removed boolean NOT NULL DEFAULT false,
    UNIQUE (family, file)
);
CREATE UNIQUE INDEX image_revisions_current ON image_revisions(family) WHERE retired_at IS NULL;

-- A temporarily disconnected site can still own library versions.
CREATE TABLE image_revision_sites (site text PRIMARY KEY, slug text NOT NULL);

CREATE TABLE image_revision_reports (
    revision text REFERENCES image_revisions(id),
    site text,
    uses integer NOT NULL CHECK (uses >= 0),
    seen_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (revision, site)
);
