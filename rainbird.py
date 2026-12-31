#!/usr/bin/env python3
import time
import math
"""Universal Devices eisy plugin for Rain Bird controllers (local HTTPS API)."""

import asyncio
import aiohttp
import udi_interface
from pyrainbird import async_client

LOGGER = udi_interface.LOGGER


class RainBirdZone(udi_interface.Node):
    id = 'arc8_zone'
    drivers = [
        {'driver': 'ST', 'value': 0, 'uom': 2},  # 0 = Idle, 1 = Running
        {'driver': 'GV0', 'value': 0, 'uom': 45}, # Run Minutes (1-60)
    ]

    def __init__(self, polyglot, primary, address, name, zone_num, controller):
        super().__init__(polyglot, primary, address, name)
        self.zone_num = zone_num
        self.controller = controller
        self.setDriver('GV0', 0, report=True, force=True)

    def cmd_on(self, command):
        try:
            duration = int(command.get('value', 5))
        except (TypeError, ValueError):
            duration = 5
        duration = max(1, min(60, duration))
        LOGGER.info(f"Starting Zone {self.zone_num} for {duration} minute(s)")
        self.controller.start_zone(self.zone_num, duration)
        self.controller.zone_end_times[int(self.zone_num)] = time.time() + (duration * 60)
        self.setDriver('ST', 1)
        self.setDriver('GV0', duration)
        time.sleep(3)
        self.controller.poll('shortPoll')

    def cmd_off(self, command):
        LOGGER.info(f"Stopping Zone {self.zone_num} (stopping all irrigation)")
        if self.controller.stop_all_zones():
            self.controller.zone_end_times.clear()
            self.setDriver('ST', 0)
            self.setDriver('GV0', 0)

    commands = {
        'DON': cmd_on,
        'DOF': cmd_off,
    }


class RainBirdController(udi_interface.Node):
    id = 'arc8_ctrl'
    drivers = [
        {'driver': 'ST', 'value': 0, 'uom': 2},   # Online/Offline
        {'driver': 'GV0', 'value': 0, 'uom': 56}, # Rain Delay (Days)
        {'driver': 'GV1', 'value': 0, 'uom': 2},  # Rain Sensor Tripped
    ]

    def __init__(self, polyglot, primary, address, name):
        super().__init__(polyglot, primary, address, name)
        self.poly = polyglot
        self.ip = None
        self.password = None
        self.num_zones = 8
        self.zone_end_times = {}
        self.loop = asyncio.new_event_loop()

        self.poly.subscribe(self.poly.START, self.start)
        self.poly.subscribe(self.poly.CUSTOMPARAMS, self.parameter_handler)
        self.poly.subscribe(self.poly.POLL, self.poll)

    def start(self):
        LOGGER.info("Rain Bird start() called - uploading profile and adding controller + zones")
        self.poly.updateProfile()
        self.poly.addNode(self)
        self.poly.setCustomParamsDoc(
            "<h3>Rain Bird Configuration</h3>"
            "<p><b>controller_ip</b>: Local IP address of your Rain Bird controller (e.g. 192.168.1.100)</p>"
            "<p><b>controller_password</b>: Local controller password (not your app login password)</p>"
            "<p><b>num_zones</b>: Number of irrigation zones on your controller (1-32, default 8)</p>"
        )
        self.poly.updateProfile()

    def parameter_handler(self, params):
        params = params or {}
        defaults = {
            'controller_ip': '',
            'controller_password': '',
            'num_zones': '8',
        }
        missing = {k: v for k, v in defaults.items() if k not in params}
        if missing:
            custom_params = udi_interface.Custom(self.poly, 'customparams')
            custom_params.load(params)
            for k, v in missing.items():
                custom_params[k] = v    
        self.ip = (params.get('controller_ip') or '').strip()
        self.password = (params.get('controller_password') or '').strip()
        try:
            self.num_zones = max(1, min(32, int(params.get('num_zones', 8))))
        except (ValueError, TypeError):
            self.num_zones = 8
        if self.ip and self.password:
            LOGGER.info(f"Configured Rain Bird controller at https://{self.ip}/stick")
            self.discover_zones()
            try:
                self.loop.run_until_complete(self._log_model_and_version())
            except Exception as e:
                LOGGER.warning(f"Could not fetch Rain Bird model/version: {e}")
            self.poll('shortPoll')
        else:
            LOGGER.warning("Missing controller_ip or controller_password in custom parameters")

    async def _log_model_and_version(self):
        timeout = aiohttp.ClientTimeout(total=10)
        connector = aiohttp.TCPConnector(ssl=False)
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            controller = self._create_client(session)
            info = await controller.get_model_and_version()
            LOGGER.info(f"Connected Rain Bird controller info: {info}")

    def discover_zones(self):
        num_zones = getattr(self, 'num_zones', 8)
        zones = list(range(1, num_zones + 1))
        self.zones = zones
        LOGGER.info(f"Discovering {len(zones)} configured zones: {zones}")
        for zone in self.zones:
            addr = f'zone_{zone}'
            self.poly.addNode(
                RainBirdZone(self.poly, self.address, addr, f'Zone {zone:02d}', zone, self)
            )
        # Remove any orphaned zone nodes above num_zones
        for zone in range(num_zones + 1, 33):
            addr = f'zone_{zone}'
            try:
                self.poly.delNode(addr)
                LOGGER.info(f"Requested removal of extra zone node: {addr}")
            except Exception as e:
                LOGGER.debug(f"Skip delNode for {addr}: {e}")

    def _create_client(self, session):
        controller = async_client.CreateController(session, self.ip, self.password)
        # Override pyrainbird 6.x hardcoded http:// URL to use HTTPS on port 443
        controller._local_client._url = f"https://{self.ip}/stick"
        return controller

    async def _fetch_status(self):
        timeout = aiohttp.ClientTimeout(total=10)
        connector = aiohttp.TCPConnector(ssl=False)
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            controller = self._create_client(session)
            zone_states = await controller.get_zone_states()
            rain_delay = await controller.get_rain_delay()
            rain_sensor = False
            try:
                rain_sensor = bool(await controller.get_rain_sensor_state())
            except Exception as e:
                LOGGER.debug(f"Rain sensor query failed: {e}")
            return zone_states, rain_delay, rain_sensor

    async def _start_zone(self, zone_num, duration_mins):
        timeout = aiohttp.ClientTimeout(total=10)
        connector = aiohttp.TCPConnector(ssl=False)
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            controller = self._create_client(session)
            await controller.irrigate_zone(zone_num, duration_mins)

    async def _stop_all(self):
        timeout = aiohttp.ClientTimeout(total=10)
        connector = aiohttp.TCPConnector(ssl=False)
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            controller = self._create_client(session)
            await controller.stop_irrigation()

    async def _set_rain_delay(self, days):
        timeout = aiohttp.ClientTimeout(total=10)
        connector = aiohttp.TCPConnector(ssl=False)
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            controller = self._create_client(session)
            await controller.set_rain_delay(days)

    def start_zone(self, zone_num, duration_mins):
        if not (self.ip and self.password):
            return False
        try:
            self.loop.run_until_complete(self._start_zone(zone_num, duration_mins))
            self.setDriver('ST', 1)
            return True
        except Exception as e:
            LOGGER.error(f"Failed to start Zone {zone_num}: {e}")
            return False

    def stop_all_zones(self):
        if not (self.ip and self.password):
            return False
        try:
            self.loop.run_until_complete(self._stop_all())
            for zone in getattr(self, 'zones', range(1, 9)):
                node = self.poly.getNode(f'zone_{zone}')
                if node:
                    node.setDriver('ST', 0)
                    node.setDriver('GV0', 0)
            self.setDriver('ST', 1)
            return True
        except Exception as e:
            LOGGER.error(f"Failed to stop irrigation: {e}")
            return False

    def cmd_stop_all(self, command):
        self.zone_end_times.clear()
        self.stop_all_zones()

    def cmd_set_delay(self, command):
        try:
            days = int(command.get('value', 0))
        except (TypeError, ValueError):
            return
        days = max(0, min(14, days))
        LOGGER.info(f"Setting rain delay to {days} day(s)")
        try:
            self.loop.run_until_complete(self._set_rain_delay(days))
            self.setDriver('GV0', days)
        except Exception as e:
            LOGGER.error(f"Failed to set rain delay: {e}")

    def cmd_query(self, command):
        self.poll('shortPoll')

    def poll(self, pollflag):
        if pollflag == 'shortPoll' and self.ip and self.password:
            try:
                zone_states, rain_delay, rain_sensor = self.loop.run_until_complete(
                    self._fetch_status()
                )
                self.setDriver('ST', 1)
                self.setDriver('GV0', int(rain_delay))
                self.setDriver('GV1', 1 if rain_sensor else 0)

                states_tuple = getattr(zone_states, 'states', ())
                for zone in getattr(self, 'zones', range(1, len(states_tuple) + 1)):
                    node = self.poly.getNode(f'zone_{zone}')
                    if node and zone - 1 < len(states_tuple):
                        if states_tuple[zone - 1]:
                            node.setDriver('ST', 1)
                            end_time = self.zone_end_times.get(int(zone))
                            if end_time is not None:
                                remaining = max(0, math.ceil((end_time - time.time()) / 60))
                                node.setDriver('GV0', remaining)
                                if remaining == 0:
                                    self.zone_end_times.pop(int(zone), None)
                            else:
                                node.setDriver('GV0', 0)
                        else:
                            node.setDriver('ST', 0)
                            node.setDriver('GV0', 0)
                            self.zone_end_times.pop(int(zone), None)
            except Exception as e:
                LOGGER.error(f"Error polling Rain Bird: {e}")
                self.setDriver('ST', 0)

    def cmd_start_program(self, command):
        val = command.get('value')
        if val is None:
            LOGGER.error("START_PROGRAM called with no program value.")
            return
        program_num = int(val)
        LOGGER.info(f"Starting Rain Bird program index {program_num} ...")
        asyncio.run(self._run_start_program(program_num))
        import time
        time.sleep(5)
        self.poll('shortPoll')

    async def _run_start_program(self, program_num: int):
        timeout = aiohttp.ClientTimeout(total=10)
        connector = aiohttp.TCPConnector(ssl=False)
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            controller = async_client.CreateController(session, self.ip, self.password)
            controller._local_client._url = f"https://{self.ip}/stick"
            try:
                await controller.set_program(program_num)
                LOGGER.info(f"Successfully triggered program index {program_num}.")
            except Exception as e:
                LOGGER.error(f"Failed to start program {program_num}: {e}")

    async def _discover_programs(self, controller):
        try:
            schedule = await controller.get_schedule()
        except Exception as e:
            LOGGER.info(f"Controller does not support get_schedule(): {e}")
            return []
        programs = getattr(schedule, "programs", None) or []
        if not programs:
            LOGGER.info("Controller responded to get_schedule(), but returned 0 programs.")
            return []
        LOGGER.info(f"Discovered {len(programs)} program(s) from get_schedule().")
        return programs

    commands = {
        'QUERY': cmd_query,
        'STOP_ALL': cmd_stop_all,
        'SET_DELAY': cmd_set_delay,
        'START_PROGRAM': cmd_start_program,
    }


if __name__ == "__main__":
    polyglot = udi_interface.Interface([])
    polyglot.start('1.0.2')
    ctrl = RainBirdController(polyglot, 'controller', 'controller', 'Rain Bird')
    polyglot.ready()
    ctrl.start()
    polyglot.runForever()
