-- Close the notification alerts a fresh clone shows after login (software update, what's new,
-- background activity), so a recorded demo is not covered by them. Runs inside the guest only.
tell application "System Events"
	tell process "NotificationCenter"
		set closed to 0
		repeat 20 times
			set found to false
			try
				repeat with w in windows
					repeat with g in (entire contents of w)
						try
							repeat with a in actions of g
								if description of a is "Close" or name of a is "AXRemoveFromParent" then
									perform a
									set closed to closed + 1
									set found to true
									exit repeat
								end if
							end repeat
						end try
						if found then exit repeat
					end repeat
					if found then exit repeat
				end repeat
			end try
			if not found then exit repeat
			delay 0.4
		end repeat
		return closed
	end tell
end tell
