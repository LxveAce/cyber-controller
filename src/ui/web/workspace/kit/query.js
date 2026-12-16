(function (root, factory) {
    "use strict";
    if (typeof module === "object" && module.exports) module.exports = factory();
    else root.CCQuery = factory();
})(globalThis, function () {
    "use strict";

    function freeze(value) {
        if (value && typeof value === "object" && !Object.isFrozen(value)) {
            Object.values(value).forEach(freeze);
            Object.freeze(value);
        }
        return value;
    }

    function filterByValue(field, value) {
        if (typeof field.id !== "string" ||
            !/^[A-Za-z_]\w*(?:\.\w+)*$/.test(field.id)) {
            throw new TypeError("Select a registered field.");
        }
        const kind = field.type;
        let literal;
        if (kind === "ip" && typeof value === "string" && /^[0-9a-f:.]+$/.test(value)) {
            literal = value;
        } else if ((kind === "number" && Number.isFinite(value)) ||
                   (kind === "boolean" && typeof value === "boolean") ||
                   (["string", "timestamp"].includes(kind) && typeof value === "string")) {
            literal = JSON.stringify(value);
        } else {
            throw new TypeError("Choose one value of the field's type.");
        }
        return field.id + " == " + literal;
    }

    function addToFilter(expression, field, value) {
        const clause = filterByValue(field, value);
        return expression.trim() ? "(" + expression + ") and " + clause : clause;
    }

    function validPage(reply, limit) {
        return reply.valid === true && reply.diagnostic === null &&
            Array.isArray(reply.page) && reply.page.length <= limit &&
            reply.page.every(row => row && typeof row === "object" && !Array.isArray(row)) &&
            Number.isSafeInteger(reply.matched) && reply.matched >= reply.page.length &&
            Number.isSafeInteger(reply.total) && reply.total >= reply.matched &&
            (reply.nextCursor === null || typeof reply.nextCursor === "string");
    }

    function validDiagnostic(error, expression) {
        return error && typeof error.message === "string" && error.message.length <= 100 &&
            Number.isInteger(error.start) && Number.isInteger(error.end) &&
            error.start >= 0 && error.start <= error.end && error.end - error.start <= 32 &&
            error.end <= Array.from(expression).length;
    }

    function createQuery({documentId, fetch, csrf}) {
        let latest = -1;
        let table, schema, result = null, applied = null;

        async function apply(input) {
            const {revision, tableRef, schemaVersion, expression, limit} = input;
            if (!Number.isSafeInteger(revision) || revision < 0) {
                throw new TypeError("Use a nonnegative request revision.");
            }
            if (revision <= latest) return null;
            latest = revision;
            if (table !== tableRef || schema !== schemaVersion) {
                table = tableRef;
                schema = schemaVersion;
                result = applied = null;
            }
            function state(status, diagnostic = null) {
                return freeze({documentId, revision, status, diagnostic, result, applied});
            }
            try {
                const response = await fetch("/api/work/query", {
                    method: "POST", credentials: "same-origin",
                    headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body: JSON.stringify(input)
                });
                if (revision !== latest) return null;
                if (!response.ok) {
                    if (response.status === 401 || response.status === 403) {
                        result = applied = null;
                        return state("denied");
                    }
                    return state(response.status === 409 ? "stale" : "failed");
                }
                const reply = await response.json();
                if (revision !== latest) return null;
                if (!Number.isSafeInteger(reply.revision)) return state("failed");
                if (reply.revision !== revision) return null;
                if (reply.valid === false && validDiagnostic(reply.diagnostic, expression)) {
                    return state("invalid", reply.diagnostic);
                }
                if (!validPage(reply, limit)) return state("failed");
                result = reply;
                applied = expression;
                return state("valid");
            } catch {
                return revision === latest ? state("failed") : null;
            }
        }
        return {apply};
    }

    function showDiagnostic(element, state) {
        const error = state.diagnostic;
        const messages = {
            denied: "Access denied. Check your table access.",
            failed: "Query failed. Check the request and try again.",
            stale: "Table changed. Refresh the table."
        };
        let message = messages[state.status] || "";
        if (error) {
            const position = error.start + 1;
            const span = error.end > position ? position + " to " + error.end : position;
            message = "At character " + span + ". " + error.message;
        }
        if (message && state.result) {
            message += state.applied.trim() ? " Showing results for " + state.applied :
                " Showing all rows.";
        }
        element.setAttribute("role", "alert");
        element.setAttribute("class", "work-query-diagnostic");
        element.textContent = message;
    }

    return Object.freeze({createQuery, filterByValue, addToFilter, showDiagnostic});
});
