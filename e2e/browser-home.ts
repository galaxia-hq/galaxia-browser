// The Browser's panel in its browser tests (browser.spec.ts): its actor and its instance in the test home, its panel
// and its stream, scripted -- the test home has no Browser, nor a Chrome to run one. Galaxia's helpers (./galaxia: the
// test home, `test` with its checks, a panel's faked connection) are linked in by playwright.config.ts.
import type { FrameLocator, Page, Request, Route } from "@playwright/test";
import { appOrigin, fakePanelSocket } from "./galaxia/test";
import { CLAUDE, GATHERER, openActor } from "./galaxia/home";

export const KEY = "0123456789abcdef";

/** Whether `url` is the Browser's panel asking its backend for `what` (galaxia.request, galaxia.stream: /api/<what>,
 * the instance in its query) -- any of its requests, `what` left out. */
const asked = (url: URL, what?: string): boolean =>
  url.origin === appOrigin("browser") &&
  (what === undefined ? url.pathname.startsWith("/api/") : url.pathname === `/api/${what}`) &&
  url.searchParams.get("instance") === KEY;

/** Its panel's request of its backend for `what` (backend.py's routes) answered by `answer` (routes added later are
 * tried first). */
export const answer = (page: Page, what: string, answer: (route: Route, request: Request) => unknown) =>
  page.route((url) => asked(url, what), (route) => answer(route, route.request()));

/** The test home's Claude Code actor (CLAUDE) as a Browser's (its session's `role`), the Browser an instance of the
 * app attached to it, the two one task (as the server keeps an app and the agent it started: task_links.py) -- in the
 * home's list's tree and in its group's apps' list, which carries that tree too (`inTask`); the home held still from
 * its first, so the server's own does not replace this one. Every request of its panel's to its backend answered {}
 * unless a test says otherwise (`answer`). */
export async function browserActors(page: Page) {
  let channel = "";
  await homeAs(page, (home) => {
    for (const a of home.gatherers.find((g: { name: string }) => g.name === GATHERER).agents)
      if (a.harness === "claude") {
        a.session = { ...(a.session || {}), role: JSON.stringify({ app: "browser", key: KEY }) };
        channel = a.channel;
      }
    return inTask(home, channel);
  });
  await groupAppsAs(page, (got) => {
    got.instances.push({ id: KEY, app: "browser", gatherer: GATHERER, folder: "/work", title: "work", data: {} });
    got.attached[KEY] = [channel];
    return inTask(got, channel);
  });
  await page.route(
    (url) => asked(url),
    (route) => route.fulfill({ json: {} }),
  );
  await fakePanelSocket(page, KEY);
}

/** The task the Browser and its actor are in: a node of the list's tree, in the test home's group. */
const TASK = "task:99";
/** A node of the list's tree, as the home and a group's apps' list carry it (`nodes`; Galaxia's @galaxia/ui/home/list):
 * a folder, task, or group or the top with a place, title or hidden mark, with the node it is in (`parent`). */
type TreeNode = {
  id: string;
  kind: string;
  parent: string | null;
  name: string;
  hidden: string | null;
  closed: string | null;
};
/** The list's tree, in what carries it: its nodes, and the node each item is under. */
type Tree = { nodes?: TreeNode[] | null; items?: Record<string, string> | null };
/** `tree` -- the home, or a group's apps' list -- with the actor of `channel` and the Browser (as "app:<id>") one task:
 * its node (TASK, at its group's top) in `nodes`, each of the two under it in `items` ({item: the node it is under});
 * the same object, changed. */
function inTask<T extends Tree>(tree: T, channel: string): T {
  const task: TreeNode = { id: TASK, kind: "task", parent: `group:${GATHERER}`, name: "", hidden: null, closed: null };
  tree.nodes = [...(tree.nodes || []).filter((n) => n.id !== TASK), task];
  tree.items = { ...(tree.items || {}), [channel]: TASK, [`app:${KEY}`]: TASK };
  return tree;
}
/** A home as a test changes it: JSON, read as it comes. */
type Home = ReturnType<typeof JSON.parse>;
/** The home the page follows as `change` makes it, held still from its first, as a load reads it: on the page's own
 * connection (the system tier's home.watch: Galaxia's shipped pageHomeAs) -- or, a Galaxia from before it ships one
 * (galaxia/connection.ts), its GET /api/home, its streams held back. */
async function homeAs(page: Page, change: (home: Home) => Home) {
  type Connection = { pageHomeAs?: (page: Page, change: (home: Home) => Home, o: { still: boolean }) => Promise<unknown> };
  const connection = (await import("./galaxia/connection").catch(() => null)) as Connection | null;
  if (connection?.pageHomeAs) return void (await connection.pageHomeAs(page, change, { still: true }));
  await page.route("**/api/home", async (route) => {
    await route.fulfill({ json: change(await (await route.fetch()).json()) });
  });
  const galaxia = (await import("./galaxia/test")) as unknown as { streamsAsRequests: (page: Page) => Promise<void> };
  await galaxia.streamsAsRequests(page);
  await page.route(
    (url) => url.pathname === "/api/stream" && url.origin !== appOrigin("browser"),
    (route) => route.abort(),
  );
}

/** A group's apps as the page lists them -- its open instances, the agents attached to each, the list's tree (`nodes`,
 * `items`, read at its `now`) -- changed on their way: on the page's own connection (the system tier's apps.list of the
 * group: Galaxia's shipped appsListedAs), or, a Galaxia from before it ships one (galaxia/connection.ts), its GET
 * /api/apps?gatherer=. */
async function groupAppsAs(page: Page, change: (got: Listed) => Listed) {
  const connection = await import("./galaxia/connection").catch(() => null);
  if (connection) return connection.appsListedAs(page, (got, group) => (group === undefined ? got : change(got)));
  await page.route("**/api/apps?gatherer=*", async (route) => {
    await route.fulfill({ json: change(await (await route.fetch()).json()) });
  });
}
/** A group's apps, as a test changes them: JSON, read as it comes. */
type Listed = ReturnType<typeof JSON.parse>;

/** The Browser's actor shown -- its row a task's, with its Browser -- the pointer then off the list, so the task's card
 * (live while hovered) does not lie over the panel. */
export async function openOwn(page: Page) {
  await openActor(page, CLAUDE);
  await page.mouse.move(0, 0);
}
/** The Browser's panel: its frame, on the app's own origin, above the actor. */
export const panel = (page: Page): FrameLocator => page.frameLocator("#top-row .app-pane[data-app=browser] iframe");

/** One frame of the Browser's stream (Response.stream, as galaxia_app's frames.py frames it): its head's length and its
 * data's length (4 bytes each; 0xFFFFFFFF: no data), its head (JSON), its data. */
function message(head: object, data: Uint8Array | null = null): Buffer {
  const h = Buffer.from(JSON.stringify(head));
  const n = data ? data.length : 0;
  const out = Buffer.alloc(8 + h.length + n);
  out.writeUInt32BE(h.length, 0);
  out.writeUInt32BE(data ? n : 0xffffffff, 4);
  h.copy(out, 8);
  if (data) Buffer.from(data).copy(out, 8 + h.length);
  return out;
}

/** The Browser's stream, as its backend sends it (backend.py's `stream`): joined again `retry` ms after it ends; a JPEG
 * frame (`frame`: base64, its bytes sent raw; "" none in it); then each state as core.py's `state` sends it. The body
 * of the stream's answer, as `route.fulfill` takes it. */
export const events = (states: object[], frame: string, retry = 150): Buffer =>
  Buffer.concat([
    message({ e: "retry", ms: retry }),
    message({ e: "frame", w: 800, h: 600 }, Buffer.from(frame, "base64")),
    ...states.map((s) =>
      message({
        e: "state",
        s: {
          tabs: [{ title: "Invoices", url: "https://example.com/invoices", loading: false }],
          active: 0,
          picks: [],
          acting: null,
          dialog: null,
          error: "",
          running: true,
          viewport: [800, 600],
          chrome: "own",
          allow: false,
          video: false,
          video_off: "",
          cursor: "",
          tip: null,
          popup: null,
          chooser: null,
          downloads: [],
          ...s,
        },
      }),
    ),
  ]);

/** The stream's answer: its frames (`events`), as the platform sends a backend's Response.stream. */
export const screen = (body: Buffer) => ({ status: 200, contentType: "application/vnd.galaxia.frames", body });
