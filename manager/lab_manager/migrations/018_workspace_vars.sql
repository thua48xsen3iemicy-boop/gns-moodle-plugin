-- The values of a lab drawn for the project of a workspace (`vars` of gns3lab.lab/2, CONTRACTS.md 2.6, 2.3;
-- lab_manager/labvars.py): {"name": "value"}, set once when the project's ticket is built, deleted with the workspace.
-- NULL: the lab has no values (or the workspace was created before this migration).
ALTER TABLE workspaces ADD COLUMN vars jsonb;
