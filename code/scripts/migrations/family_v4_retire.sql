-- Run inside the Society upgrade transaction before regenerating Family programs.
-- Match each shipped field separately, leaving authored siblings in place.
CREATE TEMP TABLE family_shipped_fields (
    trigger_name text, field_name text, digest text, PRIMARY KEY(trigger_name, field_name, digest)
) ON COMMIT DROP;
INSERT INTO family_shipped_fields VALUES
    ('info_forward','guide','e277d1f2e05541f0b95c0c0a01052af2d4d738a37174cca626d365dea1e80dc4'),
    ('info_forward','prompt','d73bbfaa7070d9f7ef7022412340b5e973f157f9db2b4bb45f2dd3b257b9e5cd'),
    ('organization','guide','b861ff1aa6dcbdc50c858861121ad4f4cb8764a94c7131a98a458394c3ea13e1'),
    ('organization','guide','eb8fabb11d9d3c87e4114911968f059ac2906e597f69919873a05ea43ba91505'),
    ('organization','prompt','09b777a64758c72cef5863d83b5403e367285fb0d07fa58c93222d1061aa42c7'),
    ('organization','prompt','d17b92a0b57c594da731bb77d5d63070ddeed369a23f90895185cdc8c84d0d9d'),
    ('queue','guide','083cc99701894a1e948a6823739b94b0536f4fac2e2fa9fa53aaeb3beb2e7d9b'),
    ('queue','guide','9a6e57751b5dc7245040db4e8eb5f4d7b9051b30c34d5b9a0017b0eeef503842'),
    ('queue','guide','a5f5ea468d115f1bff1fafe897ecc805f4d54d2a2007b53d5a8f294e307aed70'),
    ('queue','guide','abbc1b83d3bc890780fbeece397e0eebd6e339be190f2ede601bb00f456ab950'),
    ('queue','guide','eec11f6ef979daa4eedbf603ff9ecdbb419518b1e099e2e6c767e22ff49785de'),
    ('queue','prompt','26b23fee7d8abd70ee2f4c4c89ecd19365b11a7e31bb35964665be860f2ca7d6'),
    ('queue','prompt','b7867680c1736165e623c2ad7fe356771be1292d77937cb2ad1aea2c2a0a078d'),
    ('recovery','guide','05cc7be73850370df7aa9f321832015fa167e8df6ed9f0fa3087bdd22cf0ceec'),
    ('recovery','guide','52d1f3221a0f86b81b434ed8323817ebe1015617c20eff7a1fda24ad44ec7bcf'),
    ('recovery','guide','5a735d94f5fb1e8dec5fb20142ff3538c92dea95daec75fd452d6f8eab3071a8'),
    ('recovery','guide','62bd275c4b8a52b2a6c324c0fd647f1fdcee7c8fca1f8ea590e000c67b97ee73'),
    ('recovery','guide','7662f8bdf1dac4cabe75a54b88e32557020452d64f4293976eff1597ae57fc78'),
    ('recovery','guide','7b5faa0977be69a3ee67b45ea3ed1aa8f7206559f304ef3697947ad837a2b2cd'),
    ('recovery','guide','c252769019ff7ef08ec7b53d4fd117274c26eb4ec66b35d149a45a7c272830e6'),
    ('recovery','prompt','e1458a8478e4153363f05982fbea4e568f27ca2fb8b6d812bd5a8e760b95ce9b'),
    ('recruit','guide','3f49d5818569e7a46f95adac7190d661b1c1917e5c5f5d0a882ab61d59aa16b9'),
    ('recruit','guide','7c99e59499a54761bd6cd712dcdd0f2ca81e7da246720f7d84146c401c9c4e54'),
    ('recruit','prompt','823c087b3ba6de34edfe0c958655479af0d556d95efe72d758d404770d435663'),
    ('review','guide','a6011f558a010bde053506e8de638f02a050006bfbd20deb1f7db75890488b08'),
    ('review','guide','f36750a8e5db11b4079d64ee6acf19403cca8f45aacf175e188b19a4054244c0'),
    ('review','prompt','ea0c9b0854b2b6734fbeec6a09d98b262600f04c3467e23652c237ada7348108'),
    ('route','guide','469951faf5b1db58fb44092d8b0efa05bab0459dab1a1d8e3f5bc7271ac43926'),
    ('route','guide','4ce2846afcca0e25969f40e06e3eb6bd490847bb18f415229e14aa9970c192ec'),
    ('route','guide','58c0072594866dad60c9f1a155448f02f0f45f6a45e54ea183add3831446817d'),
    ('route','guide','80fbef0741d7f09d3c7c17db1963b6b03b811682e182274b30518444cfc4bde2'),
    ('route','guide','9e5d88129f61036be78cdb1e21e2ec0d5e2ca6df00360b7f82ef3661839f19a6'),
    ('route','guide','bd74fef7d0567c61490b5170774f62b515914b9c2eb44c067cbcec068e63c6d0'),
    ('route','guide','d4d84f032c75cb567480a7616ed3ec8235cc100d27b6865b682cc19756b98862'),
    ('route','prompt','181a6c880d5631957c68bb1a974def9618bc29eb7a89e8720676c11d4822b21f'),
    ('route','prompt','64bfcbadd36e19f53f87bc621fd037e1ce58ef065d073595d7e59ae9d4ff95d2'),
    ('route_review','guide','1231177538673c6391b8b780c20b0f6822b6b53833159b8e1c167c9a568075a3'),
    ('route_review','guide','3c0a1b7c3ab7afabd1f741a5a74ae3c5bcf9ff4ed175d69c189a8931510e54d7'),
    ('route_review','guide','61522a32d4ff592afff99fa7f99fad3db3d44e7dc73effb58d04770804de40bc'),
    ('route_review','guide','9cf8401f6d571382c453d2728be8adde6e38c4cfb5faaf9510fe95b2f717582c'),
    ('route_review','guide','9ee60c39b6cde3e49c21a86e113b92b99f45885d8c27d1151480c1ad3f7428d6'),
    ('route_review','guide','a155073851de172042f045a9c94c0aed36bd08a5d9692b9caec674674a7f79e0'),
    ('route_review','guide','d48a347397047e87bd45e0abd2618d61fd40c17a830e0fa8a6fc774d2f86d1f4'),
    ('route_review','prompt','ab1416a7ed5fd9c65fbc5c5c75e051445cc0dd3f75f107b137ec1cf4da2a5d5a'),
    ('summary','guide','0a17ca000cbfa2d5b8eb86598ff74f2d8364076d48bd3e980aa958d860cd06b0'),
    ('summary','guide','37057e8d2f36a40facb4f04e4fef2ca3d09e7283cd6920f6f25214971736e672'),
    ('summary','guide','45e57adb43d6156ea2f5f047799be4d21eb43877ddfb23bce650ad903b724ef2'),
    ('summary','guide','58c5df9f860b7eaf83729502aca5efe9926c0b8205f230885de0635e5f82e5e3'),
    ('summary','guide','5d652ab56639e85e2efb4ca21f42b40761e7e17a01c201200fe11e1e7c1d158f'),
    ('summary','guide','7f81cbcd564c63775f96f00e14a6621883870855aa48ce36720a8ffe30ce77bd'),
    ('summary','guide','8055e241411b6a1fa20a051f304cf2014442a4253dd1df12a529073b1b3c9b23'),
    ('summary','guide','a843e8c8a963198092b7d27417cb4d68042a1b4b0875a1a9a47b842badf83c61'),
    ('summary','guide','d54a5ec92a8324b8f814025d970b999ae784636fcdf16f70ea4fab5430a21611'),
    ('summary','guide','e78bfbfb5fabdbbd74e69f4bcda2b60d0f4a45014fba49e85f0e34a91b6d677f'),
    ('summary','prompt','22309eb7e42ac21fd04cc3e67c345a40bd9c4b8927a49e3126820cf92c80e2ad'),
    ('summary','prompt','3c68cd62f6b228610d57c3dbaf9bfea768ad777953f9f2e4dcc58902306e5567'),
    ('summary','prompt','cf48802dec533aac5ab7491cf3c1469a37a1173316167850583eaf330ff733c9');
DO $migration$
DECLARE
    edge record;
    profile record;
    task record;
    field_name text;
    path text[];
    config jsonb;
BEGIN
    FOR edge IN
        SELECT e.edge_id, e.config_json FROM lineage_edges e
        JOIN function_block_elements el ON el.element_id=e.edge_id
        JOIN families f ON f.family_id=el.function_block_id AND f.lineage_id=e.lineage_id
        WHERE e.edge_type='route' AND el.element_key NOT LIKE 'workflow:%' AND e.config_json ? 'invoke_profiles'
        FOR UPDATE OF e
    LOOP
        config := edge.config_json;
        FOR profile IN SELECT * FROM jsonb_each(config->'invoke_profiles') LOOP
            path := ARRAY['invoke_profiles',profile.key,'arguments','family_tasks','value'];
            FOR task IN SELECT * FROM jsonb_each(config #> path) LOOP
                IF task.key IN ('progress','quota') THEN
                    config := config #- array_append(path,task.key);
                    CONTINUE;
                END IF;
                FOR field_name IN SELECT s.field_name FROM family_shipped_fields s
                    WHERE s.trigger_name=task.key AND
                        s.digest=encode(sha256(convert_to(task.value->>s.field_name,'UTF8')), 'hex')
                LOOP
                    config := config #- (path || ARRAY[task.key,field_name]);
                END LOOP;
            END LOOP;
        END LOOP;
        IF config <> edge.config_json THEN
            UPDATE lineage_edges SET config_json=config WHERE edge_id=edge.edge_id;
        END IF;
    END LOOP;
END
$migration$;
UPDATE family_relays SET relay_json=relay_json - ARRAY['supervision','progress','activity_review']
WHERE relay_json ?| ARRAY['supervision','progress','activity_review'];
DROP TABLE IF EXISTS family_task_dispatches, family_quota_reviews, family_quota_migrations;

-- Migrate the facade-addressed cells and their expiry without overwriting a
-- concurrently or previously migrated value. Run under the upgrade lock.
DO $cells$
DECLARE
    mapping record;
    document jsonb;
    section text;
    old_key text;
    new_key text;
    before jsonb;
BEGIN
    FOR mapping IN SELECT f.lineage_id, f.family_id, fr.resident_id, k.kind
        FROM families f JOIN family_residents fr USING(family_id)
        CROSS JOIN (VALUES ('corrections'),('preferences'),('activity'),('review')) k(kind)
        WHERE fr.role='facade'
    LOOP
        old_key := 'family_' || mapping.kind || '_' || mapping.resident_id;
        new_key := 'family.' || mapping.family_id || '.' ||
            CASE WHEN mapping.kind IN ('activity','review') THEN 'personal_' ELSE '' END || mapping.kind;
        SELECT cells_json INTO document FROM lineage_shared_state
            WHERE lineage_id=mapping.lineage_id AND (cells_json->'cells' ? old_key OR cells_json->'expiration_observations' ? old_key) FOR UPDATE;
        IF NOT FOUND THEN CONTINUE; END IF;
        FOREACH section IN ARRAY ARRAY['cells','expires_at','expiration_observations'] LOOP
            before := document #> ARRAY[section,old_key];
            IF before IS NULL THEN CONTINUE; END IF;
            IF document->section ? new_key AND document #> ARRAY[section,new_key] <> before THEN
                RAISE EXCEPTION 'Conflicting Family cells in %: % and %',mapping.lineage_id,old_key,new_key;
            END IF;
            document := jsonb_set(document #- ARRAY[section,old_key], ARRAY[section,new_key],before);
        END LOOP;
        UPDATE lineage_shared_state SET cells_json=document || jsonb_build_object(
            'revision', COALESCE((document->>'revision')::bigint,0)+1,
            'updated_at',current_timestamp) WHERE lineage_id=mapping.lineage_id;
    END LOOP;
END
$cells$;

-- release_snapshot.install removes the retired source columns after replacing their dependent view.
DROP TABLE family_shipped_fields;
