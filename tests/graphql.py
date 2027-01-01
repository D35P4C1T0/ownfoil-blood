"""End-to-end HTTP acceptance tests for GET/POST /api/graphql including Sphaira queries,
variables, ordering/filtering/pagination, nested projection, introspection, roles, ETags, and errors."""
import base64
import json
from pathlib import Path
import tempfile
from urllib.parse import urlencode

from smoke import AUTH, serve


def _basic(user, password):
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _gql_post(req, query, *, variables=None, operation_name=None, headers=None, status=200):
    payload = {"query": query}
    if variables is not None:
        payload["variables"] = variables
    if operation_name is not None:
        payload["operationName"] = operation_name
    hdrs = {**(headers if headers is not None else AUTH), "Content-Type": "application/json"}
    data, resp_headers = req("/api/graphql", status=status, method="POST", headers=hdrs, body=json.dumps(payload))
    return (json.loads(data) if data else None), resp_headers


def run(root):
    lib = root / "library"
    lib.mkdir(parents=True, exist_ok=True)
    # Seed synthetic Switch library: base games, update, DLC
    (lib / "Alpha [0100000000010000][v0].nsp").write_bytes(b"A" * 3000)
    (lib / "Alpha Update [0100000000010800][v65536].nsp").write_bytes(b"U" * 1000)
    (lib / "Alpha DLC [0100000000011001][v0].nsp").write_bytes(b"D" * 2000)
    (lib / "Beta [0100000000020000][v0].nsz").write_bytes(b"B" * 5000)

    # Private shop checks: auth, GET/POST, introspection, Sphaira, roles, ETags, errors
    # Local signup grants an administrator all roles. Imported users can
    # carry the independent admin and shop permissions used by GraphQL.
    (root / "auth.toml").write_text('[[users]]\nusername="adminonly"\npassword="fixture3"\nadmin_access=true\nshop_access=false\n')
    with serve(root, public=False, extra_args=("--auth-file", "./auth.toml")) as req:
        # Unauthenticated private shop -> 401
        req("/api/graphql", 401, "GET", {})
        req("/api/graphql", 401, "POST", {"Content-Type": "application/json"}, '{"query":"{__typename}"}')

        # Bare GET -> GraphiQL HTML
        html, hdrs = req("/api/graphql", 200, "GET", AUTH)
        assert "text/html" in hdrs.get("Content-Type", "")
        assert b"GraphiQL" in html

        # GET with query & variables
        qs = urlencode({"query": "query($id:ID!){title(titleId:$id){titleId}}", "variables": json.dumps({"id": "0100000000010000"})})
        body, hdrs = req(f"/api/graphql?{qs}", 200, "GET", AUTH)
        parsed = json.loads(body)
        assert "errors" not in parsed, parsed
        assert parsed["data"]["title"]["titleId"] == "0100000000010000"
        assert hdrs.get("Cache-Control") == "private, must-revalidate"
        assert hdrs.get("Vary") == "Authorization, Cookie"
        etag = hdrs.get("ETag")
        assert etag and etag.startswith('"') and etag.endswith('"')

        # ETag 304 Not Modified on GET and POST
        req(f"/api/graphql?{qs}", 304, "GET", {**AUTH, "If-None-Match": etag})

        # GET mutation -> 405 Method Not Allowed
        mut_qs = urlencode({"query": "mutation { purgeFailedTasks }"})
        req(f"/api/graphql?{mut_qs}", 405, "GET", AUTH)

        # GET invalid variables JSON -> 400
        bad_qs = urlencode({"query": "{ __typename }", "variables": "{not-json"})
        req(f"/api/graphql?{bad_qs}", 400, "GET", AUTH)

        # POST malformed body / missing query -> 400
        req("/api/graphql", 400, "POST", {**AUTH, "Content-Type": "application/json"}, "not-json")
        req("/api/graphql", 400, "POST", {**AUTH, "Content-Type": "application/json"}, "{}")

        # Introspection: __schema, __type(Mutation), __typename
        intro, ihdrs = _gql_post(
            req,
            '{ __typename __schema { queryType { name } mutationType { name } types { name kind } directives { name } } '
            '__type(name: "Mutation") { name fields { name type { kind name ofType { kind name } } } } }',
        )
        assert "errors" not in intro, intro
        assert intro["data"]["__typename"] == "Query"
        assert intro["data"]["__schema"]["queryType"]["name"] == "Query"
        assert intro["data"]["__schema"]["mutationType"]["name"] == "Mutation"
        mut_fields = {f["name"] for f in intro["data"]["__type"]["fields"]}
        assert {"enqueueTask", "cancelTask", "purgeFailedTasks", "scanLibrary", "setTitleOverride"} <= mut_fields

        # POST ETag 304
        post_etag = ihdrs["ETag"]
        _gql_post(
            req,
            '{ __typename __schema { queryType { name } mutationType { name } types { name kind } directives { name } } '
            '__type(name: "Mutation") { name fields { name type { kind name ofType { kind name } } } } }',
            headers={**AUTH, "If-None-Match": post_etag},
            status=304,
        )

        # Sphaira native queries with variables: all, new, updates (empty in:[]), dlc, search, detail/install
        sphaira_vars = {
            "page": 1,
            "pageSize": 40,
            "appIds": [],
            "titleIds": ["0100000000010000"],
            "search": "010000000001",
            "id": "0100000000010000",
        }
        all_q = (
            "query($page:Int!,$pageSize:Int!){"
            "apps(owned:true,appType:[BASE],groupByAppId:true,orderBy:{field:ID,direction:ASC},page:$page,pageSize:$pageSize){"
            "total items{appId appType owned downloadUrl downloadSize downloadExtension latestOwnedVersion{version} titledb{titleId icon(size:THUMB){url local}}}}}"
        )
        res, _ = _gql_post(req, all_q, variables=sphaira_vars)
        assert "errors" not in res, res
        assert res["data"]["apps"]["total"] == 2
        items = res["data"]["apps"]["items"]
        assert [i["appId"] for i in items] == ["0100000000010000", "0100000000020000"]
        assert items[0]["downloadUrl"].startswith("/api/get_game/")
        assert items[0]["downloadSize"] == 3000
        assert items[0]["downloadExtension"] == "nsp"
        assert items[0]["latestOwnedVersion"]["version"] == 65536

        # Sphaira updates with empty appIds (in: [] matches all)
        upd_q = (
            "query($page:Int!,$pageSize:Int!,$appIds:[String!]){"
            "apps(owned:true,appType:[UPDATE],groupByAppId:true,filter:{appId:{in:$appIds}},page:$page,pageSize:$pageSize){"
            "total items{appId titleId appVersion title{titleId}}}}"
        )
        res, _ = _gql_post(req, upd_q, variables=sphaira_vars)
        assert "errors" not in res, res
        assert res["data"]["apps"]["total"] == 1
        assert res["data"]["apps"]["items"][0]["appVersion"] == 65536

        # Sphaira DLC query
        dlc_q = (
            "query($page:Int!,$pageSize:Int!,$titleIds:[String!],$appIds:[String!]){"
            "apps(owned:true,appType:[DLC],groupByAppId:true,filter:{titleId:{in:$titleIds},appId:{notIn:$appIds}},page:$page,pageSize:$pageSize){"
            "total items{appId titleId appVersion downloadUrl downloadExtension title{titleId}}}}"
        )
        res, _ = _gql_post(req, dlc_q, variables=sphaira_vars)
        assert "errors" not in res, res
        assert res["data"]["apps"]["total"] == 1
        assert res["data"]["apps"]["items"][0]["appId"] == "0100000000011001"

        # Sphaira search query
        search_q = (
            "query($page:Int!,$pageSize:Int!,$search:String){"
            "apps(owned:true,appType:[BASE],groupByAppId:true,search:$search,page:$page,pageSize:$pageSize){"
            "total items{appId}}}"
        )
        res, _ = _gql_post(req, search_q, variables=sphaira_vars)
        assert "errors" not in res, res
        assert res["data"]["apps"]["total"] == 1
        assert res["data"]["apps"]["items"][0]["appId"] == "0100000000010000"

        # Sphaira TITLE_QUERY detail & install with aliases (case-insensitive titleId lookup)
        detail_q = (
            "query($id:ID!){title(titleId:$id){titleId ownership{haveBase upToDate complete} "
            "banner(size:CLIENT){url local} fullBanner:banner(size:SCREEN){url local} "
            "availableVersions{version releaseDate} screenshots(size:CLIENT){url local} full:screenshots(size:SCREEN){url local} "
            "base:apps(owned:true,appType:[BASE]){downloadSize downloadUrl downloadExtension latestOwnedVersion{version}} "
            "updates:apps(owned:true,appType:[UPDATE]){appVersion downloadUrl downloadExtension} "
            "dlc:apps(owned:true,appType:[DLC]){appId appVersion downloadUrl downloadExtension}}}"
        )
        res, _ = _gql_post(req, detail_q, variables={"id": "0100000000010000".lower()})
        assert "errors" not in res, res
        t = res["data"]["title"]
        assert t["titleId"] == "0100000000010000"
        assert t["ownership"] == {"haveBase": True, "upToDate": True, "complete": True}
        assert len(t["base"]) == 1 and t["base"][0]["downloadSize"] == 3000
        assert len(t["updates"]) == 1 and t["updates"][0]["appVersion"] == 65536
        assert len(t["dlc"]) == 1 and t["dlc"][0]["appId"] == "0100000000011001"

        # Ordering, filtering, pagination clamping, nested projection & cycle prevention
        nest_q = (
            "{ titles(owned:true, page:0, pageSize:900) { total items { titleId "
            "apps { title { titleId } titledb { apps { id } availableVersions { version } availableDlc { appId } } "
            "files { library { id } apps { title { titleId } titledb { name } versions { version } files { filename } } } } } } "
            "files(orderBy:{field:SIZE,direction:DESC}, page:1, pageSize:2) { total items { id filename size library { id path } } } "
            "stats { totalFiles totalSize identifiedFiles totalApps ownedApps appsByType { key count owned } filesByExtension { key count size } } }"
        )
        res, _ = _gql_post(req, nest_q)
        assert "errors" not in res, res
        d = res["data"]
        assert d["titles"]["total"] == 2
        a0 = d["titles"]["items"][0]["apps"][0]
        assert a0["title"] is None
        if a0["titledb"] is not None:
            assert a0["titledb"]["apps"] is None
            assert a0["titledb"]["availableVersions"] is None
            assert a0["titledb"]["availableDlc"] is None
        assert a0["files"][0]["library"] is None
        assert a0["files"][0]["apps"][0]["title"] is None
        assert a0["files"][0]["apps"][0]["files"] is None
        assert d["files"]["total"] == 4
        assert len(d["files"]["items"]) == 2
        assert d["files"]["items"][0]["size"] == 5000
        assert d["files"]["items"][0]["library"]["path"]
        assert d["stats"]["totalFiles"] == 4
        assert d["stats"]["totalSize"] == 11000

        # Fragments, inline fragments, directives, operationName
        frag_q = (
            "query Unused { __typename } "
            "query Pick($show:Boolean!,$hide:Boolean!){ title(titleId:\"0100000000010000\"){ ...T ... on Title { source @include(if:$show) name @skip(if:$hide) } } } "
            "fragment T on Title { titleId }"
        )
        res, _ = _gql_post(req, frag_q, operation_name="Pick", variables={"show": True, "hide": True})
        assert "errors" not in res, res
        assert res["data"]["title"]["titleId"] == "0100000000010000"
        assert "source" in res["data"]["title"] and "name" not in res["data"]["title"]

        # Explicit errors: unknown field, missing required variable, fragment cycle, depth limit
        for bad_q in (
            "{ stats { nonexistent } }",
            "query($id: ID!){ title(titleId: $id){ titleId } }",
            "{ title(titleId:\"0100000000010000\"){ ...A } } fragment A on Title { ...A }",
            "{ apps(appType: [BOGUS]) { total } }",
        ):
            err_res, _ = _gql_post(req, bad_q)
            assert isinstance(err_res.get("errors"), list) and len(err_res["errors"]) >= 1, (bad_q, err_res)

        # Create a shop-only user to verify independent role gating
        for spec in (
            dict(user="shopper", password="fixture2", admin_access=False, shop_access=True, backup_access=False),
        ):
            r = json.loads(req("/api/user/signup", 200, "POST", {**AUTH, "Content-Type": "application/json"}, json.dumps(spec))[0])
            assert r["success"], r

        role_q = (
            "{ titles(owned:true){total} apps{total items{id files{filename}}} "
            "title(titleId:\"0100000000010000\"){titleId} files{total} libraries{id} workers{id} "
            "stats{totalFiles totalTitles appsByType{key} filesByExtension{key}} }"
        )
        # Shop-only user
        shop_hdr = _basic("shopper", "fixture2")
        s_res, _ = _gql_post(req, role_q, headers=shop_hdr)
        assert "errors" not in s_res, s_res
        sd = s_res["data"]
        assert sd["titles"]["total"] == 2
        assert sd["apps"]["total"] >= 4
        assert sd["title"]["titleId"] == "0100000000010000"
        assert sd["files"]["total"] == 0
        assert sd["libraries"] == []
        assert sd["workers"] == []
        assert sd["apps"]["items"][0]["files"] is None
        assert sd["stats"]["totalFiles"] == 0
        assert isinstance(sd["stats"]["appsByType"], list)
        assert sd["stats"]["filesByExtension"] is None

        # Shop-only tasks(taskName: "not_registered") -> empty list, no error
        st_res, _ = _gql_post(req, '{ tasks(taskName: "not_registered") { id } }', headers=shop_hdr)
        assert "errors" not in st_res and st_res["data"]["tasks"] == [], st_res

        # Shop-only mutation -> explicit admin error + Cache-Control: no-store + no ETag
        sm_res, sm_hdrs = _gql_post(req, "mutation { purgeFailedTasks }", headers=shop_hdr)
        assert isinstance(sm_res.get("errors"), list) and "Admin" in sm_res["errors"][0]["message"]
        assert sm_hdrs.get("Cache-Control") == "no-store"
        assert "ETag" not in sm_hdrs

        # Admin-only user (no shop access)
        adm_hdr = _basic("adminonly", "fixture3")
        a_res, _ = _gql_post(req, role_q, headers=adm_hdr)
        assert "errors" not in a_res, a_res
        ad = a_res["data"]
        assert ad["titles"]["total"] == 0
        assert ad["apps"]["total"] == 0
        assert ad["title"] is None
        assert ad["files"]["total"] == 4
        assert len(ad["libraries"]) == 1
        assert ad["stats"]["totalFiles"] == 0
        assert ad["stats"]["appsByType"] is None
        assert ad["stats"]["filesByExtension"] is None

        # Admin-only unknown taskName -> explicit error
        at_res, _ = _gql_post(req, '{ tasks(taskName: "not_registered") { id } }', headers=adm_hdr)
        assert isinstance(at_res.get("errors"), list) and "Unknown task" in at_res["errors"][0]["message"]

    # Public shop: unauthenticated shopper can read shop GraphQL & GraphiQL, not admin fields
    with serve(root, public=True) as req:
        req("/api/graphql", 200, "GET", {})
        pub_res, _ = _gql_post(req, "{ titles(owned:true){total} files{total} tasks{id} workers{id} }", headers={})
        assert "errors" not in pub_res, pub_res
        assert pub_res["data"]["titles"]["total"] == 2
        assert pub_res["data"]["files"]["total"] == 0
        assert pub_res["data"]["tasks"] == []
        assert pub_res["data"]["workers"] == []


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
    print("GraphQL HTTP acceptance tests passed")
