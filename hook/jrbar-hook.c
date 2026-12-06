/*
 * jrbar-hook: the compiled hook shim.
 *
 * Agent providers (Claude Code, Codex, ...) run this at every hook event.
 * It reads the payload from stdin, hands it to the JR-Bar daemon over the
 * hook-ingress socket in the existing wire format
 * (src/jrbar/hook_ingress_protocol.py) and exits 0. When the daemon is not
 * listening, the frame did not get through whole, or the daemon answered
 * refused_full or refused_closed, the payload is appended to
 * <state>/<provider>.pending.jsonl with the time it was queued and the
 * daemon drains that file later (src/jrbar/hook_pending.py). The
 * file rotates to <provider>.overflow.jsonl at MAX_SPOOL_BYTES. If its lock
 * cannot be obtained, a complete private *.pending.jsonl file is published.
 * Nothing here
 * can block an agent: everything after the payload is read is bounded by
 * HARD_BUDGET_MS -- by DECIDE_WAIT_MS for the verdict wait of --decide,
 * below -- timed on a monotonic clock, and every failure path exits 0.
 * A payload past MAX_PAYLOAD is not forwarded whole: for Claude and Codex a
 * small "payload_truncated" record stands in for it (see build_metadata).
 *
 *   jrbar-hook --provider <id> [--log <path>] [--decide]
 *
 * For --provider cursor or gemini (or with --emit-empty-json) the shim
 * prints "{}" on stdout, as Cursor's and Gemini CLI's hook
 * contract requires; otherwise it prints nothing.
 *
 * --decide is used for Claude Code, Codex and OpenCode permission requests.
 * Delivery is unchanged and keeps its budget; the
 * shim then stays on the socket for up to DECIDE_WAIT_MS while the daemon
 * holds the request for an explicit Approve or Deny from any JR-Bar
 * surface, and prints the verdict line the daemon sends: the provider's own
 * {"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":...}}.
 * A lapsed hold, a released request, a daemon that is down or a reply that
 * does not look like a verdict all print nothing, which is the documented
 * "no decision" for both agents: their own prompt carries on. The wait is
 * bounded here, not by the daemon, and the installed hook timeout (60 s) is
 * longer, so the agent never has to kill the shim.
 *
 *   jrbar-hook --statusline [--then <command>]
 *
 * --statusline is Claude Code's statusLine command (opt-in, installed by
 * `jrbar agent-monitor install claude-statusline`). It hands the statusLine
 * JSON to the daemon as a frame of kind "statusline", which the daemon keeps
 * only the session id, the model and the rate limits of and which never
 * counts as a hook event, so it never keeps a session alive. Nothing is
 * spooled when the daemon is down: a status line is only worth its moment.
 * It then prints <state>/statusline.txt, the daemon's one line (at most
 * STATUSLINE_TEXT_BYTES; nothing when the file is missing or empty).
 * --then runs the person's previous statusLine command, the one it wrapped,
 * with the same stdin through /bin/sh (as Claude Code runs it) and prints
 * its output after JR-Bar's line, bounded by THEN_BUDGET_MS and
 * THEN_OUTPUT_BYTES.
 */
#include <errno.h>
#include <fcntl.h>
#include <libproc.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <sysexits.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>

#define MAX_PAYLOAD (1024 * 1024)
/* The spool is bounded here, not by the daemon: while it is down nothing
 * else trims the file, and a multi-agent session spooled 53 MB at ~23 MB/h
 * (2026-09-22). */
#define MAX_SPOOL_BYTES (16 * 1024 * 1024)
#define HARD_BUDGET_MS 250
#define REPLY_TIMEOUT_MS 200
#define DECIDE_ADMISSION_MS 1500
/* Kept back from delivery for the spool's lock, so a frame the budget cut
 * short can still wait out another shim's append or rotation. */
#define SPOOL_RESERVE_MS 10
/* How long --decide waits for the verdict once the payload is in hand
 * (src/jrbar/hook_ingress_protocol.py HOOK_DECISION_WAIT_MS). */
#define DECIDE_WAIT_MS 50000
/* The disposition line plus the verdict line; a reply that would not fit
 * is not a verdict (MAX_HOOK_DECISION_BYTES). */
#define MAX_REPLY_BYTES (64 + 64 * 1024)
#define DECISION_PREFIX "{\"hookSpecificOutput\":"
#define MAGIC "JRBARHOOK\x01"
/* --statusline: the daemon's line, and the wrapped command's bounds. */
#define STATUSLINE_TEXT_BYTES 256
#define THEN_BUDGET_MS 3000
#define THEN_OUTPUT_BYTES 4096

/* Every deadline and elapsed time in this file runs on now_ms(), a clock
 * that only moves forward and that nothing sets: an NTP correction or the
 * owner changing the date cannot lengthen a 250 ms wait by the size of the
 * step, and a wake from sleep cannot make a 50 s decide window look spent.
 * CLOCK_UPTIME_RAW rather than CLOCK_MONOTONIC because on macOS the latter
 * keeps counting through sleep: UPTIME_RAW is the clock poll(2) times its own
 * timeout on, and the daemon's time.monotonic() and the agents' hook timers
 * run on it too, so all of them agree about how much of a wait is left. */
static uint64_t now_ms(void) {
    struct timespec ts = { 0, 0 };
    clock_gettime(CLOCK_UPTIME_RAW, &ts);
    return (uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u;
}

/* The wall clock, for the one thing that is a date rather than a duration:
 * the time stamped on a spooled record, so a late drain logs the event when
 * it happened. Never used for a budget. */
static uint64_t wall_ms(void) {
    struct timespec ts = { 0, 0 };
    clock_gettime(CLOCK_REALTIME, &ts);
    return (uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u;
}

static size_t utf8_sequence(const unsigned char *s, size_t size) {
    unsigned char lead = s[0];
    size_t width = lead < 0xc2 ? 0 : lead < 0xe0 ? 2 : lead < 0xf0 ? 3 : lead < 0xf5 ? 4 : 0;
    if (!width || width > size) return 0;
    for (size_t i = 1; i < width; i++) {
        if ((s[i] & 0xc0) != 0x80) return 0;
    }
    if ((lead == 0xe0 && s[1] < 0xa0) || (lead == 0xed && s[1] >= 0xa0)
        || (lead == 0xf0 && s[1] < 0x90) || (lead == 0xf4 && s[1] >= 0x90)) return 0;
    return width;
}

/* JSON-escape src into dst (which must hold 6*len+1 bytes). */
static size_t json_escape(char *dst, const char *src, size_t len) {
    static const char hex[] = "0123456789abcdef";
    size_t o = 0;
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)src[i];
        if (c == '"' || c == '\\') { dst[o++] = '\\'; dst[o++] = (char)c; }
        else if (c == '\n') { dst[o++] = '\\'; dst[o++] = 'n'; }
        else if (c == '\r') { dst[o++] = '\\'; dst[o++] = 'r'; }
        else if (c == '\t') { dst[o++] = '\\'; dst[o++] = 't'; }
        else if (c < 0x20) {
            dst[o++] = '\\'; dst[o++] = 'u'; dst[o++] = '0'; dst[o++] = '0';
            dst[o++] = hex[c >> 4]; dst[o++] = hex[c & 15];
        } else if (c >= 0x80) {
            size_t width = utf8_sequence((const unsigned char *)src + i, len - i);
            if (width) {
                memcpy(dst + o, src + i, width);
                o += width;
                i += width - 1;
            } else {
                memcpy(dst + o, "\\ufffd", 6);
                o += 6;
            }
        } else dst[o++] = (char)c;
    }
    dst[o] = 0;
    return o;
}

static void state_dir(char *out, size_t cap) {
    const char *explicit = getenv("JRBAR_STATE_DIR");
    const char *xdg = getenv("XDG_STATE_HOME");
    const char *home = getenv("HOME");
    if (explicit && *explicit) snprintf(out, cap, "%s", explicit);
    else if (xdg && *xdg) snprintf(out, cap, "%s/jrbar", xdg);
    else if (home && *home) snprintf(out, cap, "%s/.local/state/jrbar", home);
    else out[0] = '\0';
    size_t length = strlen(out);
    while (length > 1 && out[length - 1] == '/') out[--length] = '\0';
}

static int private_state_directory(const struct stat *info) {
    return S_ISDIR(info->st_mode) && info->st_uid == geteuid() && !(info->st_mode & 0077);
}

static int checked_state_dir(const char *dir) {
    struct stat info;
    if (!*dir) return 0;
    if (lstat(dir, &info) < 0) return errno == ENOENT;
    return private_state_directory(&info);
}

static double parent_start_time(pid_t ppid) {
    struct proc_bsdinfo info;
    if (proc_pidinfo(ppid, PROC_PIDTBSDINFO, 0, &info, sizeof info) != (int)sizeof info) return -1.0;
    return (double)info.pbi_start_tvsec + (double)info.pbi_start_tvusec / 1e6;
}

/* ---- A payload past MAX_PAYLOAD ----------------------------------------
 *
 * It is never forwarded or spooled whole. Dropping it silently left the
 * daemon blind to the event: a PostToolUse carrying base64 screenshots was a
 * tool that never seemed to finish, a PermissionRequest for a very large Write
 * was an ask nobody saw. The shim keeps the event, session and tool metadata
 * in a record marked "payload_truncated":true. It scans the buffered head and
 * at most one extra window. On a large regular file the extra window is at
 * the end. The scan tracks strings and nesting so a key inside a tool's
 * output cannot name the event.
 *
 * What is kept: plain printable-ASCII strings (a session id, a tool name) of
 * bounded length, copied verbatim, so the record is valid JSON and valid UTF-8
 * by construction; and the call's own tool_input when it is a whole object of
 * at most META_INPUT_BYTES. The input is what names the request a PostToolUse
 * resolves (the daemon derives the request id from the turn, the tool and
 * this input), and a screenshot tool's input is a few bytes while its
 * response is the megabyte. When the input is too large to keep (or the head
 * ends inside it) the record carries instead a 64-bit FNV-1a fingerprint of
 * the first META_INPUT_BYTES of its text, in 16 hex digits: two different
 * huge calls in one session then differ, and a call's ask and its
 * PostToolUse, both cut down, agree. Everything else, the content included,
 * is left behind. If the scan hits its bound, it keeps the identity fields
 * it found. A complete scan without an event or session has no usable hook. */
#define META_VALUE_BYTES 256
#define META_PATH_BYTES 1024
#define META_INPUT_BYTES (64 * 1024)
#define META_RECORD_BYTES (META_INPUT_BYTES + 8192)

struct meta_key { const char *name; size_t cap; };
/* Order is the order they are written. The first two are required;
 * transcript_path stays only because the daemon tells a Grok session that
 * reached it through Claude's hook slot from a Claude one by it. */
static const struct meta_key META_KEYS[] = {
    { "hook_event_name", META_VALUE_BYTES },
    { "session_id", META_VALUE_BYTES },
    { "tool_name", META_VALUE_BYTES },
    { "turn_id", META_VALUE_BYTES },
    { "agent_id", META_VALUE_BYTES },
    { "parent_agent_id", META_VALUE_BYTES },
    { "parentAgentId", META_VALUE_BYTES },
    { "parent_thread_id", META_VALUE_BYTES },
    { "parent_session_id", META_VALUE_BYTES },
    { "subagent_id", META_VALUE_BYTES },
    { "parent_conversation_id", META_VALUE_BYTES },
    { "child_session_id", META_VALUE_BYTES },
    { "child_subagent_id", META_VALUE_BYTES },
    { "parent_subagent_id", META_VALUE_BYTES },
    { "subagentId", META_VALUE_BYTES },
    { "subagentType", META_VALUE_BYTES },
    { "callingSessionId", META_VALUE_BYTES },
    { "callingToolUseId", META_VALUE_BYTES },
    { "transcript_path", META_PATH_BYTES },
};
#define META_KEY_COUNT (sizeof META_KEYS / sizeof META_KEYS[0])

/* FNV-1a, 64 bit: no secret, no security claim, just a stable short name
 * for the leading bytes of a call's input. */
static uint64_t fnv1a64(const char *p, size_t n) {
    uint64_t hash = 14695981039346656037ULL;
    for (size_t i = 0; i < n; i++) {
        hash ^= (unsigned char)p[i];
        hash *= 1099511628211ULL;
    }
    return hash;
}

#define META_EXTRA_BYTES (128 * 1024)
#define META_LINEAGE_LOOKAHEAD 8192
#define META_SCAN_TIMEOUT_MS 30

struct json_input {
    const char *bytes;
    size_t pos, len, remaining;
    uint64_t deadline;
    int read_more, cut_short;
    char chunk[8192];
};

static int json_peek(struct json_input *in) {
    if (in->pos == in->len) {
        if (!in->read_more) return EOF;
        if (!in->remaining) {
            in->cut_short = 1;
            return EOF;
        }
        uint64_t now = now_ms();
        if (!in->deadline) in->deadline = now + META_SCAN_TIMEOUT_MS;
        int left = now < in->deadline ? (int)(in->deadline - now) : 0;
        struct pollfd ready = { STDIN_FILENO, POLLIN, 0 };
        int status = poll(&ready, 1, left);
        if (status <= 0) {
            in->cut_short = 1;
            return EOF;
        }
        size_t bytes = in->remaining < sizeof in->chunk ? in->remaining : sizeof in->chunk;
        ssize_t n = read(STDIN_FILENO, in->chunk, bytes);
        if (n <= 0) return EOF;
        in->remaining -= (size_t)n;
        in->bytes = in->chunk;
        in->pos = 0;
        in->len = (size_t)n;
    }
    return (unsigned char)in->bytes[in->pos];
}

static int json_space(int c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

static int json_nonspace(struct json_input *in) {
    int c;
    while (json_space(c = json_peek(in))) in->pos++;
    return c;
}

/* Consume a complete value without retaining a large string or nested object.
 * The caller gets up to cap bytes and can tell whether the value fit. */
static size_t json_capture(struct json_input *in, char *out, size_t cap, int *complete) {
    int first = json_peek(in);
    int compound = first == '{' || first == '[';
    int string = first == '"';
    int quoted = 0, escaped = 0;
    size_t length = 0, depth = 0;
    *complete = 0;
    for (int c; (c = json_peek(in)) != EOF;) {
        if (!compound && !string && (c == ',' || c == '}' || c == ']' || json_space(c))) {
            *complete = length != 0;
            break;
        }
        if (length < cap) out[length] = (char)c;
        if (length <= cap) length++;
        in->pos++;
        if (quoted) {
            if (escaped) escaped = 0;
            else if (c == '\\') escaped = 1;
            else if (c == '"') {
                quoted = 0;
                if (string) { *complete = 1; break; }
            }
        } else if (c == '"') {
            quoted = 1;
        } else if (compound) {
            if (c == '{' || c == '[') depth++;
            else if ((c == '}' || c == ']') && --depth == 0) { *complete = 1; break; }
        }
    }
    return length;
}

static int hex_quad(const char *value, size_t length) {
    int code = 0;
    if (length < 4) return -1;
    for (size_t i = 0; i < 4; i++) {
        int c = value[i];
        if (c >= '0' && c <= '9') code = 16 * code + c - '0';
        else if (c >= 'a' && c <= 'f') code = 16 * code + c - 'a' + 10;
        else if (c >= 'A' && c <= 'F') code = 16 * code + c - 'A' + 10;
        else return -1;
    }
    return code;
}

static int plain_metadata(const char *value, size_t length, int path) {
    for (size_t i = 0; i < length; i++) {
        unsigned char c = (unsigned char)value[i];
        if (c < 0x20 || c == 0x7f) return 0;
        if (c == '\\') {
            if (!path || ++i >= length) return 0;
            if (value[i] == '\\' || value[i] == '"' || value[i] == '/') continue;
            if (value[i] != 'u') return 0;
            int code = hex_quad(value + i + 1, length - i - 1);
            if (code < 0x20 || code == 0x7f || (code >= 0xdc00 && code <= 0xdfff)) return 0;
            i += 4;
            if (code >= 0xd800 && code <= 0xdbff) {
                if (length - i < 7 || value[i + 1] != '\\' || value[i + 2] != 'u') return 0;
                int low = hex_quad(value + i + 3, length - i - 3);
                if (low < 0xdc00 || low > 0xdfff) return 0;
                i += 6;
            }
            continue;
        }
        if (c <= 0x7e) continue;
        if (!path) return 0;
        size_t continuation;
        if (c >= 0xc2 && c <= 0xdf) continuation = 1;
        else if (c >= 0xe0 && c <= 0xef) continuation = 2;
        else if (c >= 0xf0 && c <= 0xf4) continuation = 3;
        else return 0;
        if (length - i <= continuation) return 0;
        unsigned char next = (unsigned char)value[i + 1];
        if ((c == 0xe0 && next < 0xa0) || (c == 0xed && next >= 0xa0)
            || (c == 0xf0 && next < 0x90) || (c == 0xf4 && next >= 0x90)) return 0;
        while (continuation--) {
            if (((unsigned char)value[++i] & 0xc0) != 0x80) return 0;
        }
    }
    return 1;
}

static int meta_put(char *out, size_t cap, size_t *o, const char *s, size_t n) {
    if (*o + n >= cap) return 0;
    memcpy(out + *o, s, n);
    *o += n;
    return 1;
}

/* The metadata record for `b[0..n)` in `out`: its length, or 0 when the head
 * and any remaining input do not name an event and a session. Keep the
 * scratch buffers off the stack for regular, small hook payloads. */
struct metadata_value { char value[META_PATH_BYTES]; size_t len; int seen; };
struct metadata {
    struct metadata_value found[META_KEY_COUNT];
    char input[META_INPUT_BYTES];
    size_t input_len;
    uint64_t fingerprint;
    int input_seen, has_fingerprint, transcript_seen;
};

/* Start at the document's closing brace. Working backwards lets us find
 * complete top-level members without treating strings or nested keys as
 * top-level members when the tail starts inside a value. */
static char *metadata_tail_object(char *tail, size_t length) {
    size_t end = length;
    while (end && json_space(tail[end - 1])) end--;
    if (!end || tail[--end] != '}') return NULL;
    size_t depth = 1;
    int quoted = 0;
    char *member = NULL;
    while (end > 0) {
        char c = tail[--end];
        if (c == '"') {
            size_t start = end;
            while (start > 0 && tail[start - 1] == '\\') start--;
            if (!start && end != 0) break;
            if ((end - start) % 2 == 0) quoted = !quoted;
            end = start;
        } else if (!quoted) {
            if (c == '}' || c == ']') depth++;
            else if (c == '{' || c == '[') {
                if (--depth == 0) return c == '{' ? tail + end : NULL;
            } else if (c == ',' && depth == 1) {
                member = tail + end;
            }
        }
    }
    if (member) *member = '{';
    return member;
}

static int metadata_complete(const struct metadata *meta) {
    return meta->found[0].len && meta->found[1].len && meta->transcript_seen && meta->input_seen;
}

static int collect_metadata(struct metadata *meta, struct json_input *in, const char *provider, int antigravity) {
    if (json_nonspace(in) != '{') return 0;
    in->pos++;
    for (;;) {
        // A little lookahead keeps lineage that follows a value just past
        // the initial buffer, without waiting for the rest of a large stream.
        if (!antigravity && metadata_complete(meta) && in->remaining > META_LINEAGE_LOOKAHEAD)
            in->remaining = META_LINEAGE_LOOKAHEAD;
        int c = json_nonspace(in);
        if (c == ',') { in->pos++; continue; }
        if (c != '"') break;
        int complete;
        char key[64];
        size_t key_size = json_capture(in, key, sizeof key - 1, &complete);
        if (!complete || json_nonspace(in) != ':') break;
        in->pos++;
        c = json_nonspace(in);
        if (key_size > sizeof key - 1 || memchr(key, '\0', key_size)) key[1] = '\0';
        else key[key_size - 1] = '\0';
        const char *name = key + 1;
        if (!antigravity && !strcmp(name, "antigravity") && !strcmp(provider, "antigravity") && c == '{') {
            if (!collect_metadata(meta, in, provider, 1)) return 0;
            continue;
        }
        if (!antigravity && !strcmp(name, "tool_input") && !meta->input_seen && c == '{') {
            meta->input_seen = 1;
            size_t bytes = json_capture(in, meta->input, sizeof meta->input, &complete);
            if (complete && bytes <= sizeof meta->input) meta->input_len = bytes;
            else {
                meta->fingerprint = fnv1a64(meta->input, bytes < sizeof meta->input ? bytes : sizeof meta->input);
                meta->has_fingerprint = 1;
            }
        } else {
            if (!antigravity && !strcmp(name, "tool_input")) meta->input_seen = 1;
            char value[META_PATH_BYTES + 2];
            size_t bytes = json_capture(in, value, sizeof value, &complete);
            if (!complete) break;
            for (size_t k = 0; k < META_KEY_COUNT; k++) {
                int matches = !antigravity && !strcmp(name, META_KEYS[k].name);
                if (k == 0 && !antigravity && !strcmp(name, "hookEventName")) matches = 1;
                if (k == 1) {
                    if (antigravity) matches = !strcmp(name, "conversationId");
                    else if (!strcmp(provider, "antigravity")) matches = 0;
                    else if (!strcmp(name, "sessionId") || !strcmp(name, "conversation_id")) matches = 1;
                }
                if (!matches) continue;
                size_t length = c == '"' ? bytes - 2 : 0;
                struct metadata_value *field = &meta->found[k];
                if (k == 1 && !strcmp(provider, "cursor") && field->seen) {
                    if (!field->len || length != field->len || memcmp(field->value, value + 1, length)) return 0;
                }
                int path = !strcmp(name, "transcript_path");
                if (!field->seen && length && length <= META_KEYS[k].cap
                    && plain_metadata(value + 1, length, path)) {
                    memcpy(field->value, value + 1, length);
                    field->len = length;
                }
                if (path) meta->transcript_seen = 1;
                field->seen = 1;
                break;
            }
        }
        if (!complete) break;
    }
    if (json_peek(in) == '}') in->pos++;
    return 1;
}

static __attribute__((noinline)) size_t build_metadata(
    const char *b, size_t n, char *out, size_t cap, const char *provider
) {
    struct metadata meta = {0};
    struct stat info;
    int file_tail = fstat(STDIN_FILENO, &info) == 0 && S_ISREG(info.st_mode)
        && info.st_size > (off_t)(n + META_EXTRA_BYTES);
    struct json_input head = {
        .bytes = b, .len = n, .remaining = file_tail ? 0 : META_EXTRA_BYTES,
        .read_more = !file_tail,
    };
    if (!collect_metadata(&meta, &head, provider, 0)) return 0;
    if (file_tail && !metadata_complete(&meta)) {
        char *tail = malloc(META_EXTRA_BYTES);
        if (tail) {
            ssize_t read_bytes = pread(STDIN_FILENO, tail, META_EXTRA_BYTES, info.st_size - META_EXTRA_BYTES);
            char *object = read_bytes > 0 ? metadata_tail_object(tail, (size_t)read_bytes) : NULL;
            if (object) {
                struct json_input end = { .bytes = object, .len = (size_t)(tail + read_bytes - object) };
                if (!collect_metadata(&meta, &end, provider, 0)) { free(tail); return 0; }
            }
            free(tail);
        }
    }
    struct metadata_value *found = meta.found;
    if (!found[1].len) {
        for (size_t k = 2; k < META_KEY_COUNT; k++) {
            if (!strcmp(META_KEYS[k].name, "child_session_id") && found[k].len) {
                found[1] = found[k];
                break;
            }
        }
    }
    if ((!found[0].len || !found[1].len) && !head.cut_short && !file_tail) return 0;
    size_t o = 0;
    if (!meta_put(out, cap, &o, "{", 1)) return 0;
    for (size_t k = 0; k < META_KEY_COUNT; k++) {
        if (!found[k].len) continue;
        if (o > 1 && !meta_put(out, cap, &o, ",", 1)) return 0;
        if (k == 1 && !strcmp(provider, "antigravity")) {
            const char *key = "\"antigravity\":{\"conversationId\":\"";
            if (!meta_put(out, cap, &o, key, strlen(key))
                || !meta_put(out, cap, &o, found[k].value, found[k].len)
                || !meta_put(out, cap, &o, "\"}", 2)) return 0;
            continue;
        }
        const char *name = k == 1 && !strcmp(provider, "cursor") ? "conversation_id" : META_KEYS[k].name;
        if (!meta_put(out, cap, &o, "\"", 1) || !meta_put(out, cap, &o, name, strlen(name))
            || !meta_put(out, cap, &o, "\":\"", 3) || !meta_put(out, cap, &o, found[k].value, found[k].len)
            || !meta_put(out, cap, &o, "\"", 1)) return 0;
    }
    if (meta.input_len) {
        const char *key = o > 1 ? ",\"tool_input\":" : "\"tool_input\":";
        if (!meta_put(out, cap, &o, key, strlen(key))
            || !meta_put(out, cap, &o, meta.input, meta.input_len)) return 0;
    }
    if (meta.has_fingerprint) {
        char text[48];
        int written = snprintf(text, sizeof text, "%s\"payload_fingerprint\":\"%016llx\"",
                               o > 1 ? "," : "", (unsigned long long)meta.fingerprint);
        if (written <= 0 || (size_t)written >= sizeof text || !meta_put(out, cap, &o, text, (size_t)written)) return 0;
    }
    const char *marker = o > 1 ? ",\"payload_truncated\":true}" : "\"payload_truncated\":true}";
    if (!meta_put(out, cap, &o, marker, strlen(marker))) return 0;
    return o;
}

/* The verdict in a --decide reply, or 0 for "print nothing". The reply is
 * the disposition line, then at most one more line: the whole line must be
 * there, must follow an "accepted" disposition and must open a
 * hookSpecificOutput document. Anything short of that is not a decision,
 * and the agent's own prompt is the safe reading of a bad reply. */
static size_t decide_verdict(const char *reply, size_t len, const char **verdict) {
    const char *newline = memchr(reply, '\n', len);
    if (!newline) return 0;
    size_t head = (size_t)(newline - reply);
    if (head != strlen("accepted") || memcmp(reply, "accepted", head) != 0) return 0;
    const char *line = newline + 1;
    size_t rest = len - head - 1;
    size_t prefix = strlen(DECISION_PREFIX);
    if (rest <= prefix || line[rest - 1] != '\n' || memcmp(line, DECISION_PREFIX, prefix) != 0) return 0;
    if (memchr(line, '\n', rest - 1)) return 0;
    *verdict = line;
    return rest;
}

/* Whether a reply opens with a disposition that leaves the payload with
 * nobody: the daemon's queue was full, or it was shutting down. It never
 * processes a frame it answered this way, so the shim spools it.
 * refused_invalid is not here: a frame the daemon cannot read would not
 * read any better from the spool. */
static int refused_for_later(const char *reply, size_t len) {
    static const char *const later[] = { "refused_full\n", "refused_closed\n" };
    for (size_t i = 0; i < sizeof later / sizeof *later; i++) {
        size_t n = strlen(later[i]);
        if (len >= n && memcmp(reply, later[i], n) == 0) return 1;
    }
    return 0;
}

/* Send the whole frame and wait for the one-line reply. 0 once the whole
 * frame is sent and the daemon did not refuse it, reply or not: it may
 * have queued the frame, so it is never re-queued. 1 when the daemon
 * refused it as full or closed; -1 when the socket was unavailable; -2
 * when the budget or an error cut the send short. A truncated frame never
 * decodes (the daemon records refused_invalid), so all three are spooled.
 *
 * With `reply` (--decide), wait for admission within the short reply
 * budget. Only an accepted frame can wait until `decide_deadline` for
 * a human verdict. */
static int deliver(const char *dir, const char *frame, size_t frame_len, uint64_t deadline,
                   char *reply, size_t reply_cap, size_t *reply_len, uint64_t decide_deadline) {
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof addr);
    addr.sun_family = AF_UNIX;
    if ((size_t)snprintf(addr.sun_path, sizeof addr.sun_path, "%s/hook-ingress.sock", dir) >= sizeof addr.sun_path) return -1;
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL, 0) | O_NONBLOCK);
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
    int connecting = connect(fd, (struct sockaddr *)&addr, sizeof addr);
    if (connecting < 0 && errno != EINPROGRESS) { close(fd); return -1; }
    struct pollfd pfd = { fd, POLLOUT, 0 };
    int64_t left = (int64_t)deadline - (int64_t)now_ms();
    if (left <= 0) { close(fd); return -1; }
    if (connecting < 0) {
        if (poll(&pfd, 1, (int)left) <= 0) { close(fd); return -1; }
        int err = 0; socklen_t errlen = sizeof err;
        if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &err, &errlen) < 0 || err) { close(fd); return -1; }
    }
    size_t sent = 0;
    while (sent < frame_len) {
        ssize_t n = send(fd, frame + sent, frame_len - sent, 0);
        if (n > 0) { sent += (size_t)n; continue; }
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            left = (int64_t)deadline - (int64_t)now_ms();
            if (left <= 0 || poll(&pfd, 1, (int)left) <= 0) { close(fd); return sent ? -2 : -1; }
            continue;
        }
        close(fd);
        return sent ? -2 : -1;
    }
    shutdown(fd, SHUT_WR);
    pfd.events = POLLIN;
    if (reply) {
        size_t got = 0;
        uint64_t read_deadline = now_ms() + DECIDE_ADMISSION_MS;
        if (read_deadline > decide_deadline) read_deadline = decide_deadline;
        int accepted = 0;
        while (got < reply_cap) {
            left = (int64_t)read_deadline - (int64_t)now_ms();
            if (left <= 0 || poll(&pfd, 1, (int)left) <= 0) break;
            ssize_t n = read(fd, reply + got, reply_cap - got);
            if (n <= 0) break;
            got += (size_t)n;
            if (!accepted && memchr(reply, '\n', got)) {
                static const char ack[] = "accepted\n";
                if (got < sizeof ack - 1 || memcmp(reply, ack, sizeof ack - 1) != 0) break;
                accepted = 1;
                read_deadline = decide_deadline;
            }
        }
        *reply_len = got;
        close(fd);
        return refused_for_later(reply, got);
    }
    left = (int64_t)deadline - (int64_t)now_ms();
    if (left > REPLY_TIMEOUT_MS) left = REPLY_TIMEOUT_MS;
    int refused = 0;
    if (left > 0 && poll(&pfd, 1, (int)left) > 0) {
        char ack[80];
        ssize_t n = read(fd, ack, sizeof ack);
        refused = n > 0 && refused_for_later(ack, (size_t)n);
    }
    close(fd);
    return refused;
}

/* Only a regular file is a spool. O_NONBLOCK keeps a named pipe planted at
 * the path from holding the agent's hook in open(2) until the agent's own
 * timeout: the open fails, or is closed again below, and the hook fails open. */
static int open_spool(const char *path) {
    int fd = open(path, O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(fd);
        return -1;
    }
    return fd;
}

/* Whether `path` still names the file `st` describes. */
static int spool_still_at(const char *path, const struct stat *st) {
    struct stat at;
    return lstat(path, &at) == 0 && at.st_ino == st->st_ino && at.st_dev == st->st_dev;
}

/* Lock the spool without blocking past `deadline`; the first try is made
 * even when the budget is spent. 0 once the lock is held and `path` still
 * names the file, -1 when the file moved (the caller reopens: a lock on it
 * would guard a file nothing appends to any more), -2 when the deadline
 * passed. */
static int lock_spool(int fd, const char *path, const struct stat *st, uint64_t deadline) {
    for (;;) {
        if (flock(fd, LOCK_EX | LOCK_NB) == 0) return spool_still_at(path, st) ? 0 : -1;
        if (errno != EWOULDBLOCK && errno != EINTR) return -2;
        if (!spool_still_at(path, st)) return -1;
        if (now_ms() >= deadline) return -2;
        usleep(250);
    }
}

/* An fd on the spool with room for `need` more bytes, holding the lock
 * until it is closed. At the cap the file is renamed to `overflow` (one
 * generation kept) and a fresh one opened: the line is always written,
 * because the newest events are the ones the daemon's live state needs.
 * When the rename fails (a read-only state directory, a directory at
 * `overflow`) the line goes on the end of the full file, past the cap:
 * every retry would find the same full file and fail the same way, and a
 * shim that retried spun until the agent's own hook timeout killed it.
 *
 * Every appender holds the lock from its size check through its write, so
 * checking for room, writing and rotating are one step and no line can
 * follow the file into `overflow`, which is never replayed. Only the
 * rotating shim used to lock: one that had found room just before another
 * renamed the file wrote its line after the rename, into the overflow
 * generation. A shared lock for appenders is not enough either: two that
 * both found room overran the cap together, and a shim at the cap ran out
 * its budget waiting for a moment with no appender inside (both measured
 * with 200 concurrent shims around a rotation). Appends take microseconds,
 * so taking turns costs nothing an agent can see.
 *
 * The daemon renames a file before it drains it and then takes the lock
 * on the renamed file, so an append already under way lands before the
 * read, and a shim that locks later finds the file moved and reopens
 * `path`. A file only moves when a drain or a rotation made progress, so
 * the shim reopens until its deadline. Failure returns no descriptor;
 * the caller publishes a complete private record instead. */
static int open_spool_with_room(const char *path, const char *overflow, size_t need,
                                uint64_t deadline, int *locked_out) {
    *locked_out = 0;
    for (;;) {
        int fd = open_spool(path);
        struct stat st;
        if (fd < 0) return -1;
        if (fstat(fd, &st) != 0) { close(fd); return -1; }
        int locked = lock_spool(fd, path, &st, deadline);
        if (locked == -2) { close(fd); return -1; }
        if (locked == 0) {
            /* The size is read under the lock: every earlier append has landed. */
            if (fstat(fd, &st) != 0 || st.st_size == 0
                || (uint64_t)st.st_size + need <= MAX_SPOOL_BYTES) {
                *locked_out = 1;
                return fd;
            }
            /* ENOENT is a drain that took the file after the lock was
             * checked; there is a fresh one to open. */
            if (rename(path, overflow) != 0 && errno != ENOENT) {
                *locked_out = 1;
                return fd;
            }
        }
        /* The file moved or was rotated. Every pass that goes round again
         * comes through here, so the loop ends at the deadline. */
        close(fd);
        if (now_ms() >= deadline) return -1;
    }
}

static int write_spool_line(int fd, const char *line, size_t length, int locked,
                             uint64_t deadline) {
    if (!locked) return 0;
    struct stat before;
    off_t original_size = -1;
    if (locked && fstat(fd, &before) == 0) original_size = before.st_size;
    size_t written = 0;
    int attempted = 0;
    while (written < length) {
        if (attempted && now_ms() >= deadline) break;
        ssize_t count = write(fd, line + written, length - written);
        attempted = 1;
        if (count > 0) {
            written += (size_t)count;
            continue;
        }
        if (count < 0 && errno == EINTR) continue;
        if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            struct pollfd ready = { fd, POLLOUT, 0 };
            int64_t left = (int64_t)deadline - (int64_t)now_ms();
            if (left <= 0) break;
            int result = poll(&ready, 1, (int)left);
            if (result < 0 && errno == EINTR) continue;
            if (result > 0) continue;
        }
        break;
    }
    if (written == length) return 1;
    if (written && original_size >= 0) {
        struct stat after;
        if (fstat(fd, &after) == 0
            && after.st_size == original_size + (off_t)written) {
            (void)ftruncate(fd, original_size);
        }
    }
    return 0;
}

/* The incomplete staging name is never discoverable by pending_hook_files.
 * mkstemp creates a private O_EXCL regular file. A hard link publishes it
 * without replacing any existing path, only after its whole record landed. */
static void write_private_pending(const char *dir, const char *provider,
                                  const char *line, size_t length, uint64_t deadline) {
    char staging[4096], published[4096];
    if ((size_t)snprintf(staging, sizeof staging, "%s/.%s.pending-stage-XXXXXX", dir, provider)
        >= sizeof staging) return;
    int fd = mkstemp(staging);
    if (fd < 0) return;
    struct stat st;
    int identified = fstat(fd, &st) == 0;
    int complete = identified && S_ISREG(st.st_mode)
        && write_spool_line(fd, line, length, 1, deadline);
    if (close(fd) != 0) complete = 0;
    if (complete && (size_t)snprintf(published, sizeof published, "%s.pending.jsonl", staging)
        < sizeof published && spool_still_at(staging, &st)) {
        (void)link(staging, published);
    }
    if (identified && spool_still_at(staging, &st)) (void)unlink(staging);
}

static int ensure_spool_directory(char *path) {
    if (mkdir(path, 0700) == 0 || errno == EEXIST) return 1;
    if (errno != ENOENT) return 0;
    char *slash = strrchr(path, '/');
    if (!slash || slash == path) return 0;
    *slash = '\0';
    int parent_ready = ensure_spool_directory(path);
    *slash = '/';
    if (!parent_ready) return 0;
    return mkdir(path, 0700) == 0 || errno == EEXIST;
}

static void queue_pending(const char *dir, const char *provider, pid_t ppid, double ppid_start,
                          uint64_t queued_at_ms, const char *payload, size_t payload_len, uint64_t deadline) {
    char path[4096], overflow[4096], directory[2048];
    if (!*dir || (size_t)snprintf(directory, sizeof directory, "%s", dir) >= sizeof directory
        || !ensure_spool_directory(directory)) return;
    // Pin the directory while publishing the spool. This is the last file
    // operation in the hook process, so no working directory needs restoring.
    int parent = open(directory, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (parent < 0) return;
    struct stat info;
    int valid = fstat(parent, &info) == 0 && private_state_directory(&info) && fchdir(parent) == 0;
    close(parent);
    if (!valid) return;
    dir = ".";
    if ((size_t)snprintf(path, sizeof path, "%s/%s.pending.jsonl", dir, provider) >= sizeof path) return;
    if ((size_t)snprintf(overflow, sizeof overflow, "%s/%s.overflow.jsonl", dir, provider) >= sizeof overflow) return;
    char *escaped = malloc(payload_len * 6 + 1);
    if (!escaped) return;
    json_escape(escaped, payload, payload_len);
    size_t cap = strlen(escaped) + 256;
    char *line = malloc(cap);
    if (!line) { free(escaped); return; }
    int n = snprintf(line, cap,
                     "{\"provider\":\"%s\",\"ppid\":%d,\"ppid_start\":%.6f,\"queued_at_ms\":%llu,\"payload\":\"%s\"}\n",
                     provider, (int)ppid, ppid_start, (unsigned long long)queued_at_ms, escaped);
    if (n > 0 && (size_t)n < cap) {
        int locked = 0;
        int fd = open_spool_with_room(path, overflow, (size_t)n, deadline, &locked);
        if (fd >= 0) {
            int complete = write_spool_line(fd, line, (size_t)n, locked, deadline);
            close(fd);
            if (!complete) write_private_pending(dir, provider, line, (size_t)n, deadline);
        } else {
            write_private_pending(dir, provider, line, (size_t)n, deadline);
        }
    }
    free(line);
    free(escaped);
}

/* Print <dir>/statusline.txt: one line, at most STATUSLINE_TEXT_BYTES, with
 * nothing past its first newline and no control characters. */
static void print_statusline_text(const char *dir) {
    char path[4096];
    if ((size_t)snprintf(path, sizeof path, "%s/statusline.txt", dir) >= sizeof path) return;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return;
    char text[STATUSLINE_TEXT_BYTES + 1];
    ssize_t n = read(fd, text, STATUSLINE_TEXT_BYTES);
    close(fd);
    if (n <= 0) return;
    size_t len = 0;
    while (len < (size_t)n && text[len] != '\n' && text[len] != '\r') {
        if ((unsigned char)text[len] < 0x20) text[len] = ' ';
        len++;
    }
    if (len == 0) return;
    fwrite(text, 1, len, stdout);
    fputc('\n', stdout);
    fflush(stdout);
}

static void kill_and_reap(pid_t pid) {
    kill(-pid, SIGKILL);
    kill(pid, SIGKILL);
    pid_t waited;
    do waited = waitpid(pid, NULL, 0); while (waited < 0 && errno == EINTR);
}

/* Run the wrapped statusLine command with the payload on its stdin and
 * copy what it prints, within THEN_BUDGET_MS; a command still running at
 * the deadline is killed with its process group. */
static void run_then(const char *command, const char *payload, size_t len, int stream_stdin) {
    int in[2], out[2];
    if (pipe(in) != 0) return;
    if (pipe(out) != 0) { close(in[0]); close(in[1]); return; }
    pid_t pid = fork();
    if (pid < 0) { close(in[0]); close(in[1]); close(out[0]); close(out[1]); return; }
    if (pid == 0) {
        signal(SIGPIPE, SIG_DFL);
        setpgid(0, 0);
        dup2(in[0], STDIN_FILENO);
        dup2(out[1], STDOUT_FILENO);
        close(in[0]); close(in[1]); close(out[0]); close(out[1]);
        execl("/bin/sh", "sh", "-c", command, (char *)NULL);
        _exit(127);
    }
    close(in[0]);
    close(out[1]);
    (void)setpgid(pid, pid);
    int in_flags = fcntl(in[1], F_GETFL, 0);
    int out_flags = fcntl(out[0], F_GETFL, 0);
    if (in_flags < 0 || out_flags < 0
        || fcntl(in[1], F_SETFL, in_flags | O_NONBLOCK) < 0
        || fcntl(out[0], F_SETFL, out_flags | O_NONBLOCK) < 0) {
        close(in[1]);
        close(out[0]);
        kill_and_reap(pid);
        return;
    }
    uint64_t deadline = now_ms() + THEN_BUDGET_MS;
    size_t sent = 0;
    char upstream[8192];
    const char *source = payload;
    char buffer[THEN_OUTPUT_BYTES];
    size_t got = 0;
    int input = in[1];
    int output = out[0];
    while (input >= 0 || output >= 0) {
        if (input >= 0 && sent == len && !stream_stdin) { close(input); input = -1; }
        if (output >= 0 && got == sizeof buffer) { close(output); output = -1; }
        if (input < 0 && output < 0) break;
        int64_t left = (int64_t)deadline - (int64_t)now_ms();
        if (left <= 0) break;
        struct pollfd ready[2];
        nfds_t count = 0;
        int input_index = -1, upstream_index = -1, output_index = -1;
        if (output >= 0) {
            output_index = (int)count;
            ready[count++] = (struct pollfd){ output, POLLIN | POLLHUP, 0 };
        }
        if (input >= 0) {
            if (sent < len) {
                input_index = (int)count;
                ready[count++] = (struct pollfd){ input, POLLOUT | POLLHUP, 0 };
            } else {
                upstream_index = (int)count;
                ready[count++] = (struct pollfd){ STDIN_FILENO, POLLIN | POLLHUP, 0 };
            }
        }
        int polled = poll(ready, count, (int)left);
        if (polled < 0 && errno == EINTR) continue;
        if (polled <= 0) break;

        if (output_index >= 0 && ready[output_index].revents) {
            for (;;) {
                ssize_t n = read(output, buffer + got, sizeof buffer - got);
                if (n > 0) { got += (size_t)n; if (got == sizeof buffer) break; continue; }
                if (n < 0 && errno == EINTR) {
                    if (now_ms() >= deadline) break;
                    continue;
                }
                if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) break;
                close(output); output = -1; break;
            }
        }
        if (upstream_index >= 0 && ready[upstream_index].revents) {
            ssize_t n = read(STDIN_FILENO, upstream, sizeof upstream);
            if (n > 0) { source = upstream; len = (size_t)n; sent = 0; }
            else if (n == 0 || (errno != EINTR && errno != EAGAIN)) stream_stdin = 0;
        }
        if (input_index >= 0 && ready[input_index].revents) {
            for (;;) {
                ssize_t n = write(input, source + sent, len - sent);
                if (n > 0) { sent += (size_t)n; if (sent == len) break; continue; }
                if (n < 0 && errno == EINTR) {
                    if (now_ms() >= deadline) break;
                    continue;
                }
                if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) break;
                close(input); input = -1; break;
            }
        }
    }
    if (input >= 0) close(input);
    if (output >= 0) close(output);
    pid_t waited;
    do waited = waitpid(pid, NULL, WNOHANG); while (waited < 0 && errno == EINTR);
    if (waited == 0) kill_and_reap(pid);
    if (got) { fwrite(buffer, 1, got, stdout); fflush(stdout); }
}

int main(int argc, char **argv) {
    uint64_t queued_at = wall_ms();
    const char *provider = NULL, *log = NULL, *then = NULL;
    int emit_empty = 0, decide = 0, statusline = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--provider") && i + 1 < argc) provider = argv[++i];
        else if (!strcmp(argv[i], "--log") && i + 1 < argc) log = argv[++i];
        else if (!strcmp(argv[i], "--emit-empty-json")) emit_empty = 1;
        else if (!strcmp(argv[i], "--decide")) decide = 1;
        else if (!strcmp(argv[i], "--statusline")) statusline = 1;
        else if (!strcmp(argv[i], "--then") && i + 1 < argc) then = argv[++i];
    }
    if (statusline) { provider = "claude"; decide = 0; emit_empty = 0; }
    else then = NULL;
    if (!provider || !*provider || strlen(provider) > 32) return 0;
    for (const char *c = provider; *c; c++) if (!((*c >= 'a' && *c <= 'z') || *c == '_')) return 0;
    int cursor = emit_empty || !strcmp(provider, "cursor") || !strcmp(provider, "gemini");
    if (cursor || statusline || decide) signal(SIGPIPE, SIG_IGN);

    char *payload = malloc(MAX_PAYLOAD + 1);
    size_t len = 0;
    if (payload) {
        while (len <= MAX_PAYLOAD) {
            ssize_t n = read(STDIN_FILENO, payload + len, MAX_PAYLOAD + 1 - len);
            if (n <= 0) break;
            len += (size_t)n;
        }
    }
    if (payload && len > MAX_PAYLOAD && !statusline) {
        /* The record replaces the payload for everything below: it is
         * delivered or spooled like any other. It is never --decide: an ask
         * whose input cannot be shown is not held for a verdict, so the shim
         * prints nothing and the agent's own prompt carries on. */
        char *meta = malloc(META_RECORD_BYTES);
        size_t meta_len = meta ? build_metadata(payload, len, meta, META_RECORD_BYTES, provider) : 0;
        if (meta_len) {
            free(payload);
            payload = meta;
            len = meta_len;
            decide = 0;
        } else {
            free(meta);
        }
    }
    if (!payload || len > MAX_PAYLOAD) {
        if (statusline) {
            char quick[2048];
            state_dir(quick, sizeof quick);
            if (checked_state_dir(quick)) print_statusline_text(quick);
            if (payload && then && *then) run_then(then, payload, len, 1);
        }
        if (cursor) puts("{}");
        free(payload);
        return 0;
    }
    /* The budget starts once the payload is in hand. The time an agent
     * takes to write and close stdin is its own; counting it left a shim
     * spawned well before its payload arrived no time to wait out another
     * shim's append (200 shims spawned before any was fed). `queued_at`
     * stays the event's queued time. */
    uint64_t received = now_ms();
    uint64_t deadline = received + HARD_BUDGET_MS;

    char dir[2048];
    state_dir(dir, sizeof dir);
    if (!checked_state_dir(dir)) {
        if (statusline && then && *then) run_then(then, payload, len, 0);
        if (cursor) puts("{}");
        free(payload);
        return 0;
    }
    char logbuf[4096];
    if (!log || *log != '/') { snprintf(logbuf, sizeof logbuf, "%s/%s.jsonl", dir, provider); log = logbuf; }

    pid_t ppid = getppid();
    double ppid_start = parent_start_time(ppid);

    size_t log_len = strnlen(log, 4096);
    char local_log[1024];
    char *escaped_log = log_len * 6 + 1 <= sizeof local_log ? local_log : malloc(log_len * 6 + 1);
    if (!escaped_log) { if (cursor) puts("{}"); free(payload); return 0; }
    json_escape(escaped_log, log, log_len);
    char header[8192];
    char decide_field[32] = "";
    if (decide) snprintf(decide_field, sizeof decide_field, ",\"decide_ms\":%d", DECIDE_WAIT_MS);
    else if (statusline) snprintf(decide_field, sizeof decide_field, ",\"kind\":\"statusline\"");
    int header_len = ppid_start >= 0
        ? snprintf(header, sizeof header, "{\"version\":1,\"provider\":\"%s\",\"log_path\":\"%s\",\"ppid\":%d,\"ppid_start\":%.6f%s}",
                   provider, escaped_log, (int)ppid, ppid_start, decide_field)
        : snprintf(header, sizeof header, "{\"version\":1,\"provider\":\"%s\",\"log_path\":\"%s\",\"ppid\":%d%s}",
                   provider, escaped_log, (int)ppid, decide_field);
    if (escaped_log != local_log) free(escaped_log);
    if (header_len <= 0 || (size_t)header_len >= sizeof header) { if (cursor) puts("{}"); return 0; }

    size_t prefix = sizeof(MAGIC) - 1 + 8;
    char *frame = malloc(prefix + (size_t)header_len + len);
    if (!frame) { if (cursor) puts("{}"); return 0; }
    memcpy(frame, MAGIC, sizeof(MAGIC) - 1);
    uint32_t h = (uint32_t)header_len, p = (uint32_t)len;
    unsigned char *lengths = (unsigned char *)frame + sizeof(MAGIC) - 1;
    lengths[0] = h >> 24; lengths[1] = h >> 16; lengths[2] = h >> 8; lengths[3] = h;
    lengths[4] = p >> 24; lengths[5] = p >> 16; lengths[6] = p >> 8; lengths[7] = p;
    memcpy(frame + prefix, header, (size_t)header_len);
    memcpy(frame + prefix + header_len, payload, len);

    char *reply = decide ? malloc(MAX_REPLY_BYTES) : NULL;
    size_t reply_len = 0;
    int result = *dir ? deliver(dir, frame, prefix + (size_t)header_len + len, deadline - SPOOL_RESERVE_MS,
                               reply, reply ? MAX_REPLY_BYTES : 0, &reply_len, received + DECIDE_WAIT_MS) : -1;
    if (statusline) {
        /* Never spooled: a status line replayed later would be stale, and
         * it is not a hook event. */
        free(frame);
        if (*dir) print_statusline_text(dir);
        if (then && *then) run_then(then, payload, len, 0);
        free(payload);
        return 0;
    }
    /* OpenCode's bridge retries refusals with an identifiers-only event. */
    int transient = decide && !strcmp(provider, "opencode");
    if (result != 0 && !transient) queue_pending(dir, provider, ppid, ppid_start, queued_at, payload, len, deadline);
    if (reply) {
        const char *verdict = NULL;
        size_t verdict_len = decide_verdict(reply, reply_len, &verdict);
        if (verdict_len) { fwrite(verdict, 1, verdict_len, stdout); fflush(stdout); }
        free(reply);
    }
    if (cursor) puts("{}");
    if (transient && result != 0) return EX_TEMPFAIL;
    return 0;
}
