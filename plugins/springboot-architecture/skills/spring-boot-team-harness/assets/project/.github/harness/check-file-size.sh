#!/usr/bin/env bash
# Advises on a production file a change takes over LIMIT bytes, or adds GROWTH bytes to when it was over already. A file
# passes that size mostly when one class does several jobs, and agents add to the file that is already there. Tools'
# defaults go from 750 lines to 2,000, no study gives a limit, and only someone who has read the code can say whether it
# belongs together. So nothing fails: the Stop hook gives this to the agent, which splits the file or says why not, and a
# pull request shows it as a warning, for the reviewer to decide. It also points out a new numbered copy, such as
# OrderService2 next to OrderService.
#
# Tests and small additions are left out: in the history of three public projects they were 515 of 522 warnings, in one of
# four commits that changed Java. Advice that comes that often is ignored.
#
# Usage: check-file-size.sh <base-commit>       the files a pull request adds or changes, as GitHub warnings
#        check-file-size.sh <commit> - < files   the files listed on stdin, one per line, in the form of the rules' advice
#
# Generated code, build output, dependencies and Flyway migrations are skipped: nobody splits those by hand. So is
# everything outside src/ of the projects .claude/harness.lock names: a frontend beside the backend has its own limits.

set -u
# About 600 lines of Java.
LIMIT=30000
GROWTH=5000
base=${1:?usage: check-file-size.sh <base-commit> [-]}

checked() {
  case "$1" in
    target/* | */target/* | build/* | */build/* | node_modules/* | */node_modules/* | dist/* | */dist/*) return 1 ;;
    *generated* | */db/migration/* | *.min.js | *.d.ts) return 1 ;;
    *.java | *.kt | *.groovy | *.scala | *.ts | *.tsx | *.js | *.jsx | *.mjs | *.vue | *.svelte | *.py) return 0 ;;
  esac
  return 1
}

if [ "${2:-}" = - ]; then
  for_agent=true
  files=$(cat)
else
  for_agent=false
  base=$(git merge-base "$base" HEAD)
  sources=$(grep -oE '"options(:[^"]+)?"' .claude/harness.lock 2> /dev/null | tr -d '"' | sed 's/^options:\{0,1\}//; s#\(.\)$#\1/#; s#$#src/#')
  files=$(git diff --name-only --diff-filter=AMR "$base" HEAD | while IFS= read -r file; do
    # A lock from before it named the projects says nothing of where they are.
    [ -n "$sources" ] || { [[ "/$file" == */src/* ]] && printf '%s\n' "$file"; }
    while IFS= read -r source; do
      [ -n "$source" ] && [ "${file#"$source"}" != "$file" ] && printf '%s\n' "$file" && break
    done <<< "$sources"
  done)
fi

numbered_copy() {
  local name=${1##*/}
  [[ ${name%.*} =~ ^(.*[^0-9])[0-9]+$ ]] && [ -f "$(dirname "$1")/${BASH_REMATCH[1]}.${name##*.}" ]
}

# In a source set for tests (src/test, src/integrationTest, src/it), or named as JavaScript and Python name theirs.
is_test() {
  local tests='/src/(test[^/]*|[^/]*Test[^/]*|it)/|/__tests__/|\.(test|spec)\.[a-z]+$|/test_[^/]*\.py$'
  [[ "/$1" =~ $tests ]]
}

# Without carriage returns: Git can check a file out with CRLF and store it with LF.
bytes() { tr -d '\r' | wc -c | tr -d ' '; }

SIZE="File size: over $((LIMIT / 1000)) KB a file mostly does several jobs. Put new code that stands on its own in a new class named for its job (OrderReports, not OrderHelper). Leave the code that was there before where it is, unless splitting it is the task"
NAME="Numbered copy: the name doesn't say what the class does. Name it for its job (OrderReports, OrderCancellation)"
sized=""
named=""
# One line per file, without its size: the hook knows advice it gave before by its text.
found() {
  if $for_agent; then printf '  %s: %s\n' "$2" "$3"; else printf '::warning file=%s::%s %s.\n' "$2" "$3" "$1"; fi
}
while IFS= read -r file; do
  file=${file%$'\r'}
  [ -n "$file" ] && [ -f "$file" ] && checked "$file" || continue
  # The harness's own files, which the team doesn't split.
  grep -qF "\"$(git rev-parse --show-prefix)$file\":" "$(git rev-parse --show-toplevel)/.claude/harness.lock" 2> /dev/null && continue
  size=$(bytes < "$file")
  before=0
  if git cat-file -e "$base:./$file" 2> /dev/null; then
    before=$(git cat-file blob "$base:./$file" | bytes)
  elif numbered_copy "$file"; then
    named+=$(found "$NAME" "$file" "This is a new numbered copy of the class next to it.")$'\n'
  fi
  is_test "$file" && continue
  what=""
  if [ "$size" -le "$LIMIT" ]; then :
  elif [ "$before" -eq 0 ]; then what="This new or moved file is over the limit."
  elif [ "$before" -le "$LIMIT" ]; then what="This change takes the file over the limit."
  elif [ $((size - before)) -ge "$GROWTH" ]; then what="This file was over the limit already and grew by $((GROWTH / 1000)) KB or more."; fi
  [ -z "$what" ] || sized+=$(found "$SIZE" "$file" "$what")$'\n'
done <<< "$files"

if $for_agent; then
  [ -z "$sized" ] || printf '%s:\n%s' "$SIZE" "$sized"
  [ -z "$named" ] || printf '%s:\n%s' "$NAME" "$named"
else
  printf '%s' "$sized$named"
fi
exit 0
