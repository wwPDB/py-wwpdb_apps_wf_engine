# pylint: disable=protected-access
##
# File:    ServerMonitorStopRequestTests.py
#
##
"""
Test cases for the monitor's handling of a stop request (killWF, restartWF, restartGoWF).

The monitor reads the pending request, kills the entry's processes and then resets the entry
to INIT. A workflow submitted for the same entry while that goes on must not be wiped by the reset.

The status tables are a small in-memory SQLite copy, so the SQL the monitor writes is really run.
"""

__docformat__ = "restructuredtext en"
__license__ = "Creative Commons Attribution 3.0 Unported"

import sqlite3
import unittest
from unittest import mock

from wwpdb.apps.wf_engine.engine import ServerMonitor as serverMonitorModule

DEP = "D_1000000001"
HOST = "engine-host"


class FakeEngineUtils:
    """Stands in for EngineUtils: runs the monitor's SQL on the in-memory tables."""

    database = None

    def __init__(self, *args, **kwargs):
        pass

    def updateConnection(self):
        pass

    def runUpdateSQL(self, sql):
        cursor = self.database.execute(sql)
        self.database.commit()
        return cursor.rowcount

    def runSelectSQL(self, sql):
        return self.database.execute(sql).fetchall()


class ServerMonitorStopRequestTests(unittest.TestCase):
    def setUp(self):
        self.database = sqlite3.connect(":memory:")
        self.addCleanup(self.database.close)
        self.database.executescript(
            """
            create table communication (ordinal integer primary key, dep_set_id text, parent_wf_class_id text,
                parent_wf_inst_id text, command text, status text, wf_class_file text, host text, activity text,
                receiver text, sender text, wf_class_id text, wf_inst_id text, actual_timestamp integer);
            create table wf_instance (ordinal integer primary key, dep_set_id text, wf_class_id text, wf_inst_id text,
                inst_status text, status_timestamp integer, owner text);
            create table wf_instance_last (dep_set_id text, wf_inst_id text, inst_status text, wf_class_id text,
                owner text, status_timestamp integer);
            """
        )
        FakeEngineUtils.database = self.database

        self.processUtils = mock.MagicMock()
        self.processUtils.getChildren.return_value = []
        patchers = [
            mock.patch.object(serverMonitorModule, "EngineUtils", FakeEngineUtils),
            mock.patch.object(serverMonitorModule, "TimeStamp"),
            mock.patch.object(serverMonitorModule, "MyLogger"),
            mock.patch.object(serverMonitorModule, "ProcessUtils", return_value=self.processUtils),
            mock.patch.object(serverMonitorModule.socket, "gethostname", return_value=HOST),
        ]
        patchers[1].start().return_value.getSecondsFromReference.return_value = 2000
        for patcher in patchers[:1] + patchers[2:]:
            patcher.start()
        for patcher in patchers:
            self.addCleanup(patcher.stop)

        self.monitor = serverMonitorModule.ServerMonitor("inst", "uploadMod", DEP)

    def requestStop(self, command="killWF"):
        """The entry's upload workflow W_001 is running and a stop request has been written for it."""
        self.database.execute(
            "insert into communication (dep_set_id, parent_wf_class_id, parent_wf_inst_id, command, status, "
            "wf_class_file, host, activity, wf_class_id, wf_inst_id, actual_timestamp) "
            "values (?, 'uploadMod', 'W_001', ?, 'PENDING', 'wf_op_uploaddep_fs_deposit.xml', ?, 'WORKING', "
            "'uploadMod', 'W_001', 1000)",
            (DEP, command, HOST),
        )
        self.database.execute("insert into wf_instance (dep_set_id, wf_class_id, wf_inst_id, inst_status, status_timestamp, owner) "
                              "values (?, 'uploadMod', 'W_001', 'running', 1000, 'x')", (DEP,))
        self.database.execute("insert into wf_instance_last values (?, 'W_001', 'running', 'uploadMod', 'x', 1000)", (DEP,))
        self.database.commit()

    def submitWorkflow(self):
        """What the upload page does after its stop request: submit the next workflow for the entry."""
        self.database.execute(
            "update communication set sender = 'DEP', receiver = 'WFE', wf_class_file = 'wf_op_uploaddep_fs_deposit.xml', "
            "wf_class_id = 'uploadMod', command = 'runWF', status = 'PENDING', actual_timestamp = 1999 "
            "where dep_set_id = ?",
            (DEP,),
        )
        self.database.execute("insert into wf_instance (dep_set_id, wf_class_id, wf_inst_id, inst_status, status_timestamp, owner) "
                              "values (?, 'uploadMod', 'W_002', 'init', 1999, 'x')", (DEP,))
        self.database.execute("update wf_instance_last set wf_inst_id = 'W_002', inst_status = 'init', status_timestamp = 1999 where dep_set_id = ?", (DEP,))
        self.database.commit()

    def runningProcess(self, onKill):
        """The monitor owns a running process for the entry; killing it runs onKill."""
        self.monitor.monitorDict[DEP] = {"depID": DEP, "classID": "uploadMod", "pid": mock.MagicMock(pid=4321), "timeStamp": 1, "status": "working"}
        self.processUtils.killProcessList.side_effect = lambda *args, **kwargs: onKill()

    def entry(self):
        return self.database.execute("select command, status, activity from communication where dep_set_id = ?", (DEP,)).fetchone()

    def instances(self):
        return dict(self.database.execute("select wf_inst_id, inst_status from wf_instance where dep_set_id = ?", (DEP,)).fetchall())

    def lastInstance(self):
        return self.database.execute("select wf_inst_id, inst_status from wf_instance_last where dep_set_id = ?", (DEP,)).fetchone()

    def testPendingStopRequestResetsEntry(self):
        """Nothing was submitted in between: the entry goes back to INIT, as before."""
        for command in ("killWF", "restartWF"):
            with self.subTest(command=command):
                self.database.execute("delete from communication")
                self.database.execute("delete from wf_instance")
                self.database.execute("delete from wf_instance_last")
                self.requestStop(command)
                self.runningProcess(lambda: None)

                self.monitor._ServerMonitor__manageProcess()

                self.assertEqual(self.entry(), (command, "INIT", "INIT"))
                self.assertEqual(self.instances(), {"W_001": "init"})
                self.processUtils.killProcessList.assert_called()

    def testStopRequestWithNothingRunningResetsEntry(self):
        self.requestStop()

        self.monitor._ServerMonitor__manageProcess()

        self.assertEqual(self.entry()[1:], ("INIT", "INIT"))
        self.processUtils.killProcessList.assert_not_called()

    def testWorkflowSubmittedWhileKillingIsKept(self):
        """The submitted workflow must survive: the reset only applies to the request it was read for."""
        for command in ("killWF", "restartWF", "restartGoWF"):
            with self.subTest(command=command):
                self.database.execute("delete from communication")
                self.database.execute("delete from wf_instance")
                self.database.execute("delete from wf_instance_last")
                self.requestStop(command)
                self.runningProcess(self.submitWorkflow)

                self.monitor._ServerMonitor__manageProcess()

                self.assertEqual(self.entry(), ("runWF", "PENDING", "WORKING"))
                self.assertEqual(self.instances()["W_002"], "init")
                self.assertEqual(self.lastInstance(), ("W_002", "init"))


if __name__ == "__main__":
    unittest.main()
