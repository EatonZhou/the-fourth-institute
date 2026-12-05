"""Core change streams. Feature owners contribute additional sources to the same streams."""
from .registry import StreamSource


def keyed(stream, table, key, *, scope="", prefix="", events="INSERT OR UPDATE OR DELETE",
          keep=False, lower=False, fixed_scope=""):
    return StreamSource(stream, table, "changes_" + stream.replace("-", "_"), events,
                        args=(stream, scope, key, prefix, "keep" if keep else "",
                              "lower" if lower else "", fixed_scope))


def catalog(stream, table, key, fields, *, resident_nodes=False):
    columns = ", ".join("OLD." + field for field in fields)
    updates = ", ".join("NEW." + field for field in fields)
    body = f"IF TG_OP='UPDATE' AND ROW({columns}) IS NOT DISTINCT FROM ROW({updates}) THEN RETURN NULL; END IF;"
    if resident_nodes:
        body += " IF NEW.node_type IS DISTINCT FROM 'resident' AND OLD.node_type IS DISTINCT FROM 'resident' THEN RETURN NULL; END IF;"
    body += f" PERFORM {{record}}('{stream}','',coalesce(NEW.{key},OLD.{key}),TG_OP<>'DELETE');"
    return StreamSource(stream, "society." + table, "discover_" + table,
                        "INSERT OR UPDATE OR DELETE", body=body)


CORE_SOURCES = (
    catalog("resident-catalog", "residents", "resident_id", ("title", "registration_state")),
    catalog("resident-catalog", "family_residents", "resident_id", ("resident_id", "family_id", "role")),
    catalog("lineage-catalog", "lineages", "lineage_id", ("title", "project_id", "description")),
    catalog("lineage-catalog", "lineage_nodes", "lineage_id", ("node_id", "node_type", "lineage_id"), resident_nodes=True),
    catalog("lineage-catalog", "families", "lineage_id", ("lineage_id", "personal_ama_id")),
    keyed("conversation", "society.conversation_events", "resident_id", events='INSERT', fixed_scope=None),
    keyed("conversation", "society.residents", "resident_id", events='DELETE', fixed_scope=None),
    keyed("mailbox", "society.conversation_question_recipients", "resident_id", scope='user_id', prefix='resident:', lower=True),
    StreamSource("mailbox", "society.resident_mailbox", "mailbox_sender",
                     "INSERT OR UPDATE OR DELETE", body="""DECLARE recipient text; rid text;
                        BEGIN
                            IF TG_OP='DELETE' THEN recipient:=OLD.author_id; rid:=OLD.resident_id;
                            ELSE recipient:=NEW.author_id; rid:=NEW.resident_id; END IF;
                            recipient:=lower(trim(ltrim(trim(recipient),'@＠')));
                            IF recipient<>'' THEN PERFORM {record}('mailbox',recipient,'resident:'||rid,true); END IF;
                        END;"""),
    StreamSource("mailbox", "society.lineage_human_notifications", "mailbox_human_notification",
                     "INSERT OR UPDATE OR DELETE", body="""PERFORM {record}('mailbox','','*',true);"""),
    StreamSource("mailbox", "portal_ui.conversation_states", "changes_mailbox",
                 "INSERT OR UPDATE OR DELETE", body="""
        IF TG_OP <> 'INSERT' AND NOT starts_with(OLD.conversation_key,'telepus:watch:') THEN
            IF TG_OP='DELETE' OR (lower(OLD.actor), OLD.conversation_key)
                              IS DISTINCT FROM (lower(NEW.actor), NEW.conversation_key) THEN
                PERFORM {record}('mailbox',lower(OLD.actor),OLD.conversation_key,false);
            END IF;
        END IF;
        IF TG_OP <> 'DELETE' AND NOT starts_with(NEW.conversation_key,'telepus:watch:') THEN
            PERFORM {record}('mailbox',lower(NEW.actor),NEW.conversation_key,true);
        END IF;"""),
    StreamSource("mailbox", "agent.chat_actor_activity", "mailbox_actor_activity",
                     "INSERT OR UPDATE OR DELETE", body="""IF TG_OP='DELETE' THEN PERFORM {record}('mailbox',lower(OLD.actor),'*',true);
                             ELSE PERFORM {record}('mailbox',lower(NEW.actor),'*',true); END IF;"""),
)
