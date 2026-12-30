"""Only the disposable browser harness imports this deterministic reporting fixture."""


def seed_reports(db):
    account = db.execute("SELECT id FROM accounts WHERE username='reportdev'").fetchone()["id"]
    ids = []
    for i in range(52):
        key = db.execute(
            """INSERT INTO credentials(account,label,verifier,created,revoked)
            VALUES(%s,%s,gen_random_uuid()::text,now()-(%s * interval '1 hour'),
            CASE WHEN %s THEN now() END) RETURNING id""",
            (account, "Batch worker" if i in (0, 51) else "Archived", i + 1, i > 0),
        ).fetchone()
        ids.append(key["id"])
    db.execute(
        """INSERT INTO requests(id,account,key_id,source,admitted,ended,model,outcome,
        prompt_tokens,completion_tokens,charged,provenance,status,code,finish_reason,timings)
        SELECT gen_random_uuid(),%s,CASE WHEN n%%2=1 THEN
          CASE WHEN n%%4=1 THEN %s::uuid ELSE %s::uuid END END,
        CASE WHEN n%%2=1 THEN 'api' ELSE 'playground' END,
        current_date - (1 + floor(n*n/2400)) * interval '1 day' + interval '15 hours',
        current_date - (1 + floor(n*n/2400)) * interval '1 day' + interval '15 hours 2 seconds',
        CASE WHEN n%%3=0 THEN 'qwen3.5-2b' ELSE 'qwen3.5-4b' END,
        CASE n%%8 WHEN 0 THEN 'rejected' WHEN 1 THEN 'cancelled' WHEN 2 THEN 'failed' ELSE 'completed' END,
        CASE WHEN n%%8=3 THEN 0 WHEN n%%8>3 THEN 2 END,
        CASE WHEN n%%8=3 THEN 0 WHEN n%%8>3 THEN 1 END,
        CASE WHEN n%%8=1 THEN 5120 WHEN n%%8>3 THEN 3 ELSE 0 END,
        CASE WHEN n%%8=1 THEN 'conservative' WHEN n%%8>=3 THEN 'measured' ELSE 'released' END,
        CASE n%%8 WHEN 0 THEN 429 WHEN 1 THEN 499 WHEN 2 THEN 503 ELSE 200 END,
        CASE WHEN n%%8=0 THEN 'quota' END,CASE WHEN n%%8>=3 THEN 'stop' END,
        CASE WHEN n%%8>2 THEN jsonb_build_object('wall_s',2,'inference_s',1,'load_ns',500000,
        'first_content_s',0.4,'queue_s',0.1,'prepare_s',0.2,'input_tps',2,'output_tps',1)
        ELSE '{}'::jsonb END FROM generate_series(0,111) n""",
        (account, ids[0], ids[-1]),
    )
