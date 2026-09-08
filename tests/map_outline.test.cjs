/* CI runs node --test "tests/*.test.cjs".
 *
 * test_map_outline.cjs falls outside that glob.
 * Load it here so CI runs the suite once
 * without renaming the published file.
 */
require("./test_map_outline.cjs");
