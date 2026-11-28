#!/bin/bash

cd "$(dirname "$0")/.." # the repository root, wherever the script is run from

# Changelog file
CHANGELOG_FILE="changelog.txt"

# Start the changelog with a header
echo "Changelog" > $CHANGELOG_FILE
echo "=========" >> $CHANGELOG_FILE

# List the tags, newest first
#tags=$(git tag --sort=-creatordate)

# List the tags, newest first
unsorted_tags=$(git tag) # list the tags
declare -A tag_dates # associative array of the commit date of each tag
for tag in $unsorted_tags; do # go through each tag and get the date of its commit
  commit_date=$(git log -1 --format=%ai "$tag")
  tag_dates["$tag"]=$commit_date
done
tags=$(for tag in "${!tag_dates[@]}"; do echo "$tag ${tag_dates[$tag]}"; done | sort -k2 -r | awk '{print $1}')

# Without any tag, build the changelog from every commit
if [ -z "$tags" ]; then
  echo "" >> $CHANGELOG_FILE
  echo "Version initiale" >> $CHANGELOG_FILE
  echo "" >> $CHANGELOG_FILE
  git log --pretty=format:"- %s" >> $CHANGELOG_FILE
else
  # Go through each tag
  for tag in $tags; do
    echo "" >> $CHANGELOG_FILE
    # Date of the tag
    tag_date=$(git log -1 --format=%ai $tag)
    echo "## $tag - Date: $tag_date" >> $CHANGELOG_FILE
    echo "" >> $CHANGELOG_FILE

    # Unless it's the first tag, compare with the previous one
    previous_tag=$(git describe --tags --abbrev=0 $tag^ 2>/dev/null)
    if [ -n "$previous_tag" ]; then
      git log $previous_tag..$tag --invert-grep --grep="^Version" --pretty=format:"- %s" >> $CHANGELOG_FILE
    else
      # First tag: every commit up to it
      git log $tag --invert-grep --grep="^Version" --pretty=format:"- %s" >> $CHANGELOG_FILE
    fi

    echo "" >> $CHANGELOG_FILE
  done
fi

echo "Changelog généré dans $CHANGELOG_FILE"
